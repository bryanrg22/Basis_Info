"""The geocoder tier of the placement check (``CAPTURE_PIN_GEOCODER``, EVAL_REPORT 177;
:mod:`basis.geo.pin_geocode`).

Where the check refused for want of a record round the search's point, the Census Geocoder's
point for the typed line is a second place to read the same records: the address point and the
footprints' recorded addresses round it decide, never the point. Every way it can fail leaves
the refusal as it was: the geocoder down, slow, answering badly or matching nothing, a match in
another state or ZIP, the records round its point naming nothing, two places, or a place other
than the one round the search's point (sources that disagree: refused, 029). It is never asked
when a record named a building, when the records disagree already, for a line without a house
number, or with the setting off.

The world here is geometric: the fake services answer what lies within the query's distance of
its point, as the real ones do, so a search 2 km off reads nothing of the house's records.
"""

from __future__ import annotations

import asyncio
import math
from typing import Any

import httpx
import pytest

from basis.api.schemas.property import PlacementCheckOut
from basis.config import Settings
from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import pin_geocode as pg
from basis.geo import registry
from basis.geo.http import PoliteClient, SourceError

LON, LAT = -94.42, 39.09
K_LAT = 6_371_008.8 * math.pi / 180
CENSUS_HOST = httpx.URL(pg.CENSUS_URL).host
NAD_HOST = httpx.URL(pc.NAD_URL).host
PARCEL_URL = "https://parcels.example.test/arcgis/rest/services/P/FeatureServer/0"
LINE = "601 Example Road, Springfield, MO 64050"


def at(east_m: float, north_m: float) -> tuple[float, float]:
    k = K_LAT * math.cos(math.radians(LAT))
    return (LON + east_m / k, LAT + north_m / K_LAT)


def square(east_m: float, north_m: float, side_m: float) -> list[list[float]]:
    return [
        list(at(east_m, north_m)),
        list(at(east_m + side_m, north_m)),
        list(at(east_m + side_m, north_m + side_m)),
        list(at(east_m, north_m + side_m)),
    ]


def building(east_m: float, north_m: float, side_m: float, recorded: str | None = None) -> dict:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"OCC_CLS": "Residential", "PROP_ADDR": recorded},
    }


def nad(number: str, street: str, east_m: float, north_m: float) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(at(east_m, north_m))},
        "properties": {
            "AddNo_Full": number,
            "StNam_Full": street,
            "Unit": None,
            "Placement": "Structure - Rooftop",
        },
    }


def lot(east_m: float, north_m: float, side_m: float, address: str, pid: str) -> dict[str, Any]:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"PARCELID": pid, "SITEADDR": address},
    }


def census_match(
    east_m: float, north_m: float, *, state: str = "MO", zip_code: str = "64050"
) -> dict[str, Any]:
    x, y = at(east_m, north_m)
    return {
        "result": {
            "input": {},
            "addressMatches": [
                {
                    "coordinates": {"x": x, "y": y},
                    "tigerLine": {"side": "L", "tigerLineId": "1"},
                    "addressComponents": {"state": state, "zip": zip_code, "city": "SPRINGFIELD"},
                    "matchedAddress": f"601 EXAMPLE RD, SPRINGFIELD, {state}, {zip_code}",
                }
            ],
        }
    }


NO_MATCH: dict[str, Any] = {"result": {"input": {}, "addressMatches": []}}

# The house stands 2,000 m east of where the search put the pin; the search landed on a
# commercial building no record names. The Census point is on the street, 20 m south of it.
HOUSE = building(2000, 0, 12, "601 EXAMPLE RD")
SHOP = building(-6, -6, 20)
HOUSE_POINT = nad("601", "Example Road", 2006, 6)
GEOCODED = census_match(2006, -20)


def _near(feature: dict[str, Any], centre: tuple[float, float], radius: float) -> bool:
    geometry = feature["geometry"]
    coords = geometry["coordinates"]
    points = [coords] if geometry["type"] == "Point" else coords[0]
    return any(pc.ground_m(centre, (p[0], p[1])) <= radius for p in points)


class World:
    """The footprints, the address points, a parcel layer and the Census Geocoder, answering
    what lies within the query's distance of its point."""

    def __init__(
        self,
        footprints: list[dict[str, Any]],
        points: list[dict[str, Any]],
        census: dict[str, Any] | None = None,
        *,
        lots: list[dict[str, Any]] | None = None,
        down: str | None = None,
        census_status: int = 200,
    ) -> None:
        self.footprints, self.points, self.census = footprints, points, census or GEOCODED
        self.lots = lots or []
        self.down = down
        self.census_status = census_status
        self.asked: list[tuple[str, dict[str, str]]] = []

    def hosts(self) -> list[str]:
        return [h for h, _ in self.asked]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        params = dict(request.url.params)
        self.asked.append((host, params))
        if host == self.down:
            return httpx.Response(503)
        if host == CENSUS_HOST:
            if self.census_status != 200:
                return httpx.Response(self.census_status, text="<html>busy</html>")
            return httpx.Response(200, json=self.census)
        lon, lat = (float(v) for v in params["geometry"].split(","))
        radius = float(params["distance"])
        if host == NAD_HOST:
            pool = self.points
        elif host == httpx.URL(PARCEL_URL).host:
            pool = self.lots
        else:
            pool = self.footprints
        body = [f for f in pool if _near(f, (lon, lat), radius)]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})


def parcel_layer() -> registry.Source:
    return registry.Source.model_validate(
        {
            "id": "test-parcels",
            "kind": "parcels",
            "name": "test parcels",
            "states": ["MO"],
            "bbox": [-96.0, 38.0, -93.0, 40.0],
            "protocol": "arcgis-feature",
            "url": PARCEL_URL,
            "terms_class": "public-domain",
            "terms_quote": "test",
            "terms_url": PARCEL_URL,
            "credit": "test",
            "fields": {"id": "PARCELID", "address": "SITEADDR"},
        }
    )


async def run(
    world: World,
    address: str | None = LINE,
    pin: tuple[float, float] | None = None,
    *,
    geocoder: bool = True,
    use_geocoder: Any = None,
    **kw: Any,
) -> dict[str, Any]:
    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(world)
    )
    options: dict[str, Any] = {
        "radius_m": pc.PIN_RADIUS_M,
        "margin_m": pc.PIN_MARGIN_M,
        "use_pin": pc.PIN_DECIDES,
        "geocoder": use_geocoder or (pg.census_geocoder(client) if geocoder else None),
    }
    options.update(kw)
    try:
        return await pc.check_pin(client, address, pin or at(0, 0), **options)
    finally:
        await client.aclose()


def house_ring() -> list[list[float]]:
    return [[round(x, 7), round(y, 7)] for x, y in square(2000, 0, 12)]


# ------------------------------------------------------------------ the tier ties


async def test_a_search_far_off_is_tied_to_the_house_by_the_records_round_the_geocoder() -> None:
    world = World([SHOP, HOUSE], [HOUSE_POINT])
    off = await run(world, geocoder=False)
    assert off["status"] == "refused" and off["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    got = await run(World([SHOP, HOUSE], [HOUSE_POINT]))
    assert got["status"] == "moved" and got["by"] == "address_point"
    assert got["building"]["outline"] == house_ring()
    assert got["moved_m"] == pytest.approx(2006, abs=10)
    assert got["disagreement"] == "the search's pin is on another building"
    assert got["address_point"]["found"] and got["address_point"]["to_search_m"] > 1900
    geo = got["geocoder"]
    assert geo["tied"] is True and geo["found"] is True and geo["why"] is None
    assert geo["to_search_m"] == pytest.approx(2006, abs=10)
    assert geo["matched"].startswith("601 EXAMPLE RD")
    assert (pg.CENSUS_SOURCE, "ok") in [(s["source"], s["status"]) for s in got["sources"]]


async def test_with_no_address_point_anywhere_the_recorded_address_round_it_ties() -> None:
    # Section 174's mo1857: no address point on record; the footprint carries the address.
    got = await run(World([SHOP, HOUSE], []))
    assert got["status"] == "moved" and got["by"] == "recorded_address"
    assert got["building"]["address_on_record"] is True and got["geocoder"]["tied"] is True


async def test_only_the_typed_line_is_sent_to_the_geocoder() -> None:
    world = World([SHOP, HOUSE], [HOUSE_POINT])
    await run(world)
    sent = [p for h, p in world.asked if h == CENSUS_HOST]
    assert sent == [{"address": LINE, "benchmark": pg.CENSUS_BENCHMARK, "format": "json"}]


async def test_a_geocoder_point_near_the_search_asks_the_address_points_once() -> None:
    # The search's point and the Census point 90 m apart: NAD's 1 km circle round the search
    # already covered the geocoder's; only the footprints round it (the house 150 m from the
    # search, past the 100 m first read) are read again.
    house = building(150, 0, 12, "601 EXAMPLE RD")
    world = World([SHOP, house], [], census_match(90, 0))
    got = await run(world)
    assert world.hosts().count(NAD_HOST) == 1
    assert got["by"] == "recorded_address" and got["geocoder"]["tied"] is True


# ------------------------------------------------------------------ the refusal stands


async def test_the_geocoders_point_alone_never_ties_a_building() -> None:
    # The Census point falls inside a building no record names: still refused.
    plain = building(2000, -26, 12)
    got = await run(World([SHOP, plain], [], census_match(2006, -20)))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    assert got["point"] is None and got["geocoder"]["tied"] is False
    assert "round the geocoder's point" in got["geocoder"]["why"]


async def test_a_geocoder_that_matches_nothing_leaves_the_refusal() -> None:
    world = World([SHOP, HOUSE], [HOUSE_POINT], NO_MATCH)
    got = await run(world)
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    assert got["geocoder"]["found"] is False and "no address range" in got["geocoder"]["why"]
    assert (pg.CENSUS_SOURCE, "none") in [(s["source"], s["status"]) for s in got["sources"]]


@pytest.mark.parametrize(("state", "zip_code"), [("KS", "64050"), ("MO", "65801")])
async def test_a_match_in_another_state_or_zip_is_not_used(state: str, zip_code: str) -> None:
    world = World(
        [SHOP, HOUSE], [HOUSE_POINT], census_match(2006, -20, state=state, zip_code=zip_code)
    )
    got = await run(world)
    assert got["status"] == "refused" and got["geocoder"]["found"] is True
    assert "another" in got["geocoder"]["why"] and got["geocoder"]["tied"] is False
    # Nothing was read round a point in the wrong place.
    assert world.hosts().count(NAD_HOST) == 1


@pytest.mark.parametrize("how", ["down", "html", "slow", "broken"])
async def test_a_geocoder_down_slow_or_broken_never_stops_the_check(
    how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(
        [SHOP, HOUSE],
        [HOUSE_POINT],
        down=CENSUS_HOST if how == "down" else None,
        census_status=200,
    )
    if how == "html":
        world.census = {"not": "the shape"}
    kw: dict[str, Any] = {}
    if how in ("slow", "broken"):
        monkeypatch.setattr(pg, "BUDGET_S", 0.05)

        async def slow(_line: str) -> pg.Geocoded:
            if how == "broken":
                raise KeyError("a bug in a geocoder")
            await asyncio.sleep(5)
            raise AssertionError("not reached")

        kw["use_geocoder"] = slow
    started = asyncio.get_running_loop().time()
    got = await run(world, **kw)
    assert asyncio.get_running_loop().time() - started < 2.0
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    assert got["geocoder"]["found"] is False and got["geocoder"]["why"] == (
        "the geocoder did not answer"
    )
    failed = [s for s in got["sources"] if s["source"] == pg.CENSUS_SOURCE]
    expected = {
        "down": E.GEO_SOURCE_HTTP,
        "html": E.GEO_SOURCE_BAD_RESPONSE,
        "slow": E.GEO_SOURCE_TIMEOUT,
        "broken": E.GEO_SOURCE_BAD_RESPONSE,
    }[how]
    assert [(s["status"], s["code"]) for s in failed] == [("failed", expected)]


async def test_the_footprints_round_it_unreadable_leave_the_refusal() -> None:
    calls = {"n": 0}
    world = World([SHOP, HOUSE], [HOUSE_POINT])
    inner = world.__call__

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host not in (CENSUS_HOST, NAD_HOST):
            calls["n"] += 1
            if calls["n"] > 1:
                return httpx.Response(503)
        return inner(request)

    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(answer)
    )
    try:
        got = await pc.check_pin(
            client,
            LINE,
            at(0, 0),
            radius_m=0,
            margin_m=3,
            use_pin=False,
            geocoder=pg.census_geocoder(client),
        )
    finally:
        await client.aclose()
    assert got["status"] == "refused" and got["geocoder"]["tied"] is False
    assert "could not be read" in got["geocoder"]["why"]


async def test_two_places_round_the_search_and_the_geocoder_are_sources_that_disagree() -> None:
    # Round the search: the address point sits in a field (030, on no building). Round the
    # geocoder: another place carrying the number and street, on a house. Refused, 029.
    field_point = nad("601", "Example Road", 300, 300)
    got = await run(World([HOUSE], [field_point, HOUSE_POINT]), pin=at(300, 290))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_AMBIGUOUS
    assert "two places" in got["why"] and got["geocoder"]["tied"] is False
    assert got["point"] is None and "parcel" not in got
    # The address point kept on the check is the one round the search's point.
    assert got["address_point"]["to_search_m"] < 20


async def test_two_places_round_the_geocoder_are_refused() -> None:
    twin = nad("601", "Example Road", 2600, 6)  # another 601 Example Road, 600 m on
    got = await run(World([SHOP, HOUSE, building(2595, 0, 12)], [HOUSE_POINT, twin]))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_AMBIGUOUS
    assert "2 places" in got["geocoder"]["why"]


async def test_two_footprints_carrying_the_address_round_it_tie_nothing() -> None:
    garage = building(2030, 0, 9, "601 EXAMPLE RD")
    got = await run(World([SHOP, HOUSE, garage], []))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    assert got["geocoder"]["tied"] is False


# ------------------------------------------------------------------ never asked


async def test_never_asked_when_a_record_named_the_building() -> None:
    near_house = building(30, 0, 12, "601 EXAMPLE RD")
    for pin in (at(36, 6), at(0, 0)):  # on it; moved onto it
        world = World([near_house], [nad("601", "Example Road", 36, 6)])
        with_tier = await run(world, pin=pin)
        assert CENSUS_HOST not in world.hosts() and "geocoder" not in with_tier
        without = await run(
            World([near_house], [nad("601", "Example Road", 36, 6)]), pin=pin, geocoder=False
        )
        assert with_tier == without


@pytest.mark.parametrize("line", ["PO Box 12, Springfield, MO", "Old Plains Highway, Plains, GA"])
async def test_never_asked_for_a_line_without_a_house_number(line: str) -> None:
    world = World([SHOP, HOUSE], [HOUSE_POINT])
    got = await run(world, address=line)
    assert CENSUS_HOST not in world.hosts() and "geocoder" not in got
    assert got["status"] == "refused"


async def test_never_asked_where_the_records_round_the_search_already_disagree() -> None:
    east = nad("601", "Example Road", 300, 0)
    west = nad("601", "Example Road", -300, 0)
    world = World([SHOP], [east, west])
    got = await run(world)
    assert got["code"] == E.GEO_PIN_NO_ADDRESS_POINT or got["code"] == E.GEO_PIN_AMBIGUOUS
    assert CENSUS_HOST not in world.hosts() and "geocoder" not in got


async def test_off_the_check_is_the_one_before() -> None:
    world = World([SHOP, HOUSE], [HOUSE_POINT])
    got = await run(world, geocoder=False)
    assert CENSUS_HOST not in world.hosts() and "geocoder" not in got
    assert set(got) == {
        "status", "by", "searched", "point", "moved_m", "building", "address_point", "why",
        "code", "disagreement", "sources",
    }  # fmt: skip


# ------------------------------------------------------------------ with the parcel tier


async def test_with_both_tiers_the_lot_round_the_geocoders_point_is_asked() -> None:
    # No address point and no recorded address anywhere: the geocoder's records tie nothing,
    # the lots round the search's point carry nothing, the lot round the geocoder's does.
    plain_house = building(2000, 0, 12)
    house_lot = lot(1990, -10, 30, "601 EXAMPLE ROAD", "L1")
    got = await run(World([SHOP, plain_house], [], lots=[house_lot]), parcels=[parcel_layer()])
    assert got["status"] == "moved" and got["by"] == "parcel"
    assert got["geocoder"]["tied"] is False and got["parcel"]["tied"] is True
    # The parcel tier alone, from the search's point 2 km off, finds no lot.
    alone = await run(
        World([SHOP, plain_house], [], lots=[house_lot]), parcels=[parcel_layer()], geocoder=False
    )
    assert alone["status"] == "refused" and alone["parcel"]["tied"] is False


async def test_sources_that_disagree_are_not_settled_by_the_lot() -> None:
    field_point = nad("601", "Example Road", 300, 300)
    house_lot = lot(1990, -10, 30, "601 EXAMPLE ROAD", "L1")
    world = World([HOUSE], [field_point, HOUSE_POINT], lots=[house_lot])
    got = await run(world, pin=at(300, 290), parcels=[parcel_layer()])
    assert got["code"] == E.GEO_PIN_AMBIGUOUS and "parcel" not in got


# ------------------------------------------------------------------ the parts


@pytest.mark.parametrize(
    ("line", "place"),
    [
        ("601 Example Rd, Springfield, MO 64050", ("MO", "64050")),
        ("601 Example Rd, Springfield, MO 64050-1234", ("MO", "64050")),
        ("601 Example Rd, Springfield, mo", ("MO", None)),
        ("601 Example Rd, Springfield", (None, None)),
        ("601 Example Rd", (None, None)),
        ("601 Example Rd NE", (None, None)),  # a direction, not Nebraska
        ("601 Example Rd, Springfield, MO,", ("MO", None)),
        ("601 Example Rd, Springfield MO 64050", ("MO", "64050")),
        ("601 Example Rd, Springfield, XX 64050", (None, None)),
    ],
)
def test_the_state_and_zip_typed(line: str, place: tuple[str | None, str | None]) -> None:
    assert pg.typed_place(line) == place


def test_a_match_is_compared_with_the_line_on_what_both_carry() -> None:
    answer = pg.Geocoded(at(0, 0), state="MO", zip="64050")
    assert pg.mismatch(answer, "601 Example Rd, Springfield, MO 64050") is None
    assert pg.mismatch(answer, "601 Example Rd, Springfield") is None
    assert "state" in str(pg.mismatch(answer, "601 Example Rd, Springfield, KS"))
    assert "ZIP" in str(pg.mismatch(answer, "601 Example Rd, Springfield, MO 65801"))
    assert pg.mismatch(pg.Geocoded(at(0, 0)), "601 Example Rd, X, KS 66000") is None


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"result": {}},
        {"result": {"addressMatches": [{"coordinates": {}}]}},
        {"result": {"addressMatches": [{"coordinates": {"x": "a", "y": 1}}]}},
        {"result": {"addressMatches": [{"coordinates": {"x": 500, "y": 1}}]}},
    ],
)
def test_an_answer_not_in_the_services_shape_is_a_source_error(answer: Any) -> None:
    with pytest.raises(SourceError) as err:
        pg.parse_census(answer)
    assert err.value.code == E.GEO_SOURCE_BAD_RESPONSE


def test_the_first_match_is_taken() -> None:
    got = pg.parse_census(census_match(10, 0))
    assert got.point == pytest.approx(at(10, 0)) and got.state == "MO" and got.zip == "64050"
    assert pg.parse_census(NO_MATCH).point is None


def test_the_geocoder_is_registered_with_its_terms() -> None:
    entry = next(s for s in registry.load() if s.id == pg.CENSUS_SOURCE)
    assert entry.kind == "geocoder" and entry.url == pg.CENSUS_URL
    assert entry.params["benchmark"] == pg.CENSUS_BENCHMARK and entry.credit
    assert entry not in registry.covering(registry.load(), 39.09, -94.42, "parcels")


def test_the_setting_is_on_by_default() -> None:
    assert Settings(_env_file=None).capture_pin_geocoder is True  # EVAL_REPORT 194


async def test_the_worker_hands_the_geocoder_only_when_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from basis.capture import worker

    seen: list[Any] = []

    async def fake(*_a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw.get("geocoder"))
        return {"status": "refused"}

    monkeypatch.setattr(pc, "check_pin", fake)
    for on in (False, True):
        check, client = worker.pin_checker(Settings(_env_file=None, capture_pin_geocoder=on))
        assert check is not None and client is not None
        await check(LINE, LAT, LON)
        await client.aclose()
    assert seen[0] is None and callable(seen[1])


async def test_every_check_the_tier_writes_reads_back_through_the_api() -> None:
    cases = [
        await run(World([SHOP, HOUSE], [HOUSE_POINT])),  # tied
        await run(World([SHOP, HOUSE], [HOUSE_POINT], NO_MATCH)),  # no match
        await run(World([SHOP, HOUSE], [HOUSE_POINT], down=CENSUS_HOST)),  # down
        await run(World([SHOP, HOUSE], [HOUSE_POINT]), geocoder=False),  # off
    ]
    read = [PlacementCheckOut.model_validate({**c, "applied": False}) for c in cases]
    assert [r.by for r in read] == ["address_point", None, None, None]
    assert read[0].geocoder is not None and read[0].geocoder.tied is True
    assert read[1].geocoder is not None and read[1].geocoder.found is False
    assert read[3].geocoder is None
    # The response keeps every member the tier writes.
    assert set(cases[0]["geocoder"]) == set(read[0].geocoder.model_dump())
