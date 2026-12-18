"""The dwelling tier of the placement check (``CAPTURE_PIN_DWELLING``, EVAL_REPORT 182;
:mod:`basis.geo.pin_dwelling`).

Where the check refused because two or more footprints near the pin carry the typed address
(a house, its garage, its barn: the federal layer gives every building on a lot the lot's
address), the largest is the dwelling when it is at least 3.5 times the next. The footprints
carrying the typed house number are read again round them first, so a barn the first read
missed counts. Every other way leaves the refusal as it was, with the tier's own reason and
code: the largest not large enough (036), buildings two places apart (037), the second read
failed (038). It never runs when a record named a building, when two address points carry the
address (029), when fewer than two buildings carry it, when the line has no house number, or
with the setting off; with the setting off the check is the one before, member for member.
"""

from __future__ import annotations

import math
from typing import Any

import httpx
import pytest

from basis.api.schemas.property import PlacementCheckOut
from basis.config import Settings
from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import pin_dwelling as pdw
from basis.geo import registry, structures
from basis.geo.http import PoliteClient

LON, LAT = -78.78, 35.78
K_LAT = 6_371_008.8 * math.pi / 180
PARCEL_URL = "https://parcels.example.test/arcgis/rest/services/P/FeatureServer/0"
LINE = "805 Example Dr, Springfield, NC 00000"
CARRIED = "805 EXAMPLE DR"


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


def building(
    east_m: float, north_m: float, side_m: float, recorded: str | None = CARRIED
) -> dict[str, Any]:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"OCC_CLS": "Residential", "PROP_ADDR": recorded},
    }


def rounded(ring: list[list[float]]) -> list[list[float]]:
    return [[round(x, 7), round(y, 7)] for x, y in ring]


# The house (16 m square, 256 m2) stands 40 m east of the searched point, beyond the check's
# reach of a building; its garage (8 m, 64 m2: 4 times smaller) beside it; both carry the
# typed address. A shed under the 40 m2 floor carries it too and never counts.
HOUSE = building(40, -6, 16)
GARAGE = building(62, -6, 8)
SHED = building(40, 14, 6)
BARN = building(40, 160, 24)  # 576 m2, 170 m north: beyond the first read round the pin
TWIN = building(62, -6, 14)  # 196 m2: a second home on the lot
NEIGHBOUR = building(80, -6, 12, "807 EXAMPLE DR")


def nad_point(east_m: float, north_m: float) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(at(east_m, north_m))},
        "properties": {
            "AddNo_Full": "805",
            "StNam_Full": "Example Drive",
            "Unit": None,
            "Placement": "Structure - Rooftop",
        },
    }


def lot(east_m: float, north_m: float, side_m: float, address: str) -> dict[str, Any]:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"PARCELID": "A1", "SITEADDR": address},
    }


def parcel_layer() -> Any:
    return registry.Source.model_validate(
        {
            "id": "test-parcels",
            "kind": "parcels",
            "name": "test parcels",
            "states": ["NC"],
            "bbox": [-80.0, 35.0, -78.0, 36.5],
            "protocol": "arcgis-feature",
            "url": PARCEL_URL,
            "terms_class": "public-domain",
            "terms_quote": "test",
            "terms_url": PARCEL_URL,
            "credit": "test",
            "fields": {"id": "PARCELID", "address": "SITEADDR"},
        }
    )


class Service:
    """The footprints (the first read round the pin, and the second read, which asks with a
    ``where`` on the house number), the address points and a parcel layer, scripted."""

    def __init__(
        self,
        first: list[dict[str, Any]],
        second: list[dict[str, Any]] | None = None,
        *,
        points: list[dict[str, Any]] | None = None,
        lots: list[dict[str, Any]] | None = None,
        second_down: bool = False,
    ) -> None:
        self.first = first
        self.second = first if second is None else second
        self.points = points or []
        self.lots = lots or []
        self.second_down = second_down
        self.wheres: list[str] = []
        self.hosts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.hosts.append(host)
        if host == httpx.URL(pc.NAD_URL).host:
            body = self.points
        elif host == httpx.URL(PARCEL_URL).host:
            body = self.lots
        else:
            where = request.url.params.get("where")
            if where is None:
                body = self.first
            else:
                self.wheres.append(where)
                if self.second_down:
                    return httpx.Response(503)
                body = self.second
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})


async def run(
    service: Service,
    address: str | None = LINE,
    pin: tuple[float, float] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(service)
    )
    options: dict[str, Any] = {
        "radius_m": pc.PIN_RADIUS_M,
        "margin_m": pc.PIN_MARGIN_M,
        "use_pin": pc.PIN_DECIDES,
        "dwelling": pdw.DEFAULT,
    }
    options.update(kw)
    try:
        return await pc.check_pin(client, address, pin or at(0, 0), **options)
    finally:
        await client.aclose()


def without_sources(check: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in check.items() if k != "sources"}


# ------------------------------------------------------------------ the tier ties


async def test_the_largest_by_a_clear_margin_is_named_the_dwelling() -> None:
    service = Service([HOUSE, GARAGE, SHED, NEIGHBOUR])
    got = await run(service)
    assert got["status"] == "moved" and got["by"] == "dwelling"
    assert got["building"]["outline"] == rounded(square(40, -6, 16))
    assert pc.inside(got["point"], [tuple(p) for p in square(40, -6, 16)])
    assert got["code"] is None and got["why"] is None
    d = got["dwelling"]
    assert d["tied"] is True and d["code"] is None and d["why"] is None
    assert d["rule"] == "largest" and d["min_ratio"] == pdw.MIN_RATIO == 3.5
    assert d["buildings"] == 2  # the shed is under the floor, the neighbour another address
    assert d["areas_m2"][0] == pytest.approx(256, rel=0.01)
    assert d["areas_m2"][1] == pytest.approx(64, rel=0.01)
    assert d["ratio"] == pytest.approx(4.0, rel=0.01)
    assert 0 < d["spread_m"] < pdw.SPREAD_M
    # The second read asked only for footprints recording the typed house number.
    assert service.wheres == ["PROP_ADDR LIKE '805 %'"]
    assert [s["source"] for s in got["sources"]].count(structures.SOURCE) == 2


async def test_a_pin_already_on_the_dwelling_stays_exactly() -> None:
    pin = at(48, 2)
    got = await run(Service([HOUSE, GARAGE]), pin=pin)
    assert got["status"] == "on_building" and got["by"] == "dwelling"
    assert tuple(got["point"]) == pytest.approx(pin)


async def test_a_pin_on_the_garage_moves_to_the_house_and_keeps_the_disagreement() -> None:
    got = await run(Service([HOUSE, GARAGE]), pin=at(66, -2))
    assert got["status"] == "moved" and got["by"] == "dwelling"
    assert got["building"]["outline"] == rounded(square(40, -6, 16))
    assert got["disagreement"] == "the search's pin is on another building"


# ------------------------------------------------------------------ the tier refuses


async def test_two_buildings_of_like_size_leave_the_refusal_with_the_reason() -> None:
    got = await run(Service([HOUSE, TWIN]))
    assert got["status"] == "refused" and got["by"] is None
    assert got["code"] in (E.GEO_PIN_NO_ADDRESS_POINT, E.GEO_PIN_OFF_BUILDING)
    d = got["dwelling"]
    assert d["tied"] is False and d["code"] == E.GEO_PIN_DWELLING_CLOSE
    assert d["ratio"] == pytest.approx(256 / 196, rel=0.01)
    assert "3.5 needed" in d["why"]


async def test_a_barn_the_first_read_missed_is_read_and_refuses() -> None:
    # The first read round the pin holds the house and garage (4 times: would tie the house);
    # the second read finds a barn 170 m off carrying the address, larger than the house
    # (EVAL_REPORT 182's h195), so the largest is no longer clear.
    service = Service([HOUSE, GARAGE], [HOUSE, GARAGE, BARN])
    got = await run(service)
    assert got["status"] == "refused" and got["by"] is None
    d = got["dwelling"]
    assert d["code"] == E.GEO_PIN_DWELLING_CLOSE and d["buildings"] == 3
    assert d["areas_m2"][0] == pytest.approx(576, rel=0.01)


async def test_buildings_two_places_apart_are_refused_as_two_places() -> None:
    far = building(300, -6, 8)  # 64 m2, 260 m from the house: another lot's
    got = await run(Service([HOUSE, far]))
    assert got["status"] == "refused"
    d = got["dwelling"]
    assert d["code"] == E.GEO_PIN_DWELLING_SPREAD and d["spread_m"] > pdw.SPREAD_M
    assert "two places" in d["why"]


async def test_a_second_read_that_fails_is_recorded_and_refuses() -> None:
    got = await run(Service([HOUSE, GARAGE], second_down=True))
    assert got["status"] == "refused" and got["by"] is None
    d = got["dwelling"]
    assert d["code"] == E.GEO_PIN_DWELLING_UNREAD and d["tied"] is False
    assert d["buildings"] == 2 and d["ratio"] is None
    assert (structures.SOURCE, "failed") in [(s["source"], s["status"]) for s in got["sources"]]


async def test_a_house_number_that_cannot_be_queried_is_never_sent_and_refuses() -> None:
    # The check's own parser keeps only plain numbers, so a quote never gets this far; the
    # tier guards its query anyway: a number other than digits, letters, - and / is never put
    # in the where clause, and the tier refuses as unread.
    service = Service([HOUSE, GARAGE])
    got = await run(service, address="805' Example Dr, Springfield, NC 00000")
    assert "dwelling" not in got and service.wheres == []

    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(service)
    )
    footprints = [fp(256, 0, "K"), fp(64, 30, "K")]
    outcomes: list[dict[str, Any]] = []
    try:
        pick, merged = await pdw.dwelling_tie(client, "K", "805'", footprints, outcomes)
    finally:
        await client.aclose()
    assert pick.code == E.GEO_PIN_DWELLING_UNREAD and pick.footprint is None
    assert service.wheres == [] and merged == footprints
    assert outcomes[0]["status"] == "failed"


# ------------------------------------------------------------------ the tier is not asked


async def test_off_the_check_is_the_one_before_member_for_member() -> None:
    off = await run(Service([HOUSE, GARAGE]), dwelling=None)
    assert "dwelling" not in off and off["status"] == "refused"
    service = Service([HOUSE, GARAGE])
    again = await run(service, dwelling=None)
    assert service.wheres == []
    assert without_sources(off) == without_sources(again)


async def test_a_building_an_address_point_named_is_never_asked_about() -> None:
    service = Service([HOUSE, GARAGE], points=[nad_point(66, -2)])
    got = await run(service)
    assert got["by"] == "address_point" and "dwelling" not in got
    assert service.wheres == []


async def test_two_address_points_carrying_the_address_are_two_places_not_the_tiers() -> None:
    service = Service([HOUSE, GARAGE], points=[nad_point(-20, 0), nad_point(400, 300)])
    got = await run(service)
    assert got["status"] == "refused" and got["address_point"]["places"] == 2
    assert "dwelling" not in got and service.wheres == []


async def test_one_building_carrying_the_address_is_the_records_not_the_tiers() -> None:
    service = Service([HOUSE, SHED, NEIGHBOUR])
    got = await run(service)
    assert got["by"] == "recorded_address" and "dwelling" not in got
    assert service.wheres == []


async def test_a_line_without_a_house_number_asks_nothing_more() -> None:
    service = Service([HOUSE, GARAGE])
    got = await run(service, address="PO Box 12, Springfield, NC")
    assert got["status"] == "refused" and "dwelling" not in got
    assert service.wheres == []


async def test_the_parcel_and_geocoder_tiers_and_this_one_never_meet() -> None:
    # Two carrying: the dwelling tier's case; the parcel and geocoder tiers are not asked,
    # whether the dwelling tier is on or off.
    asked_geocoder: list[str] = []

    async def geocoder(line: str) -> Any:
        asked_geocoder.append(line)
        raise AssertionError("the geocoder tier was asked")

    lots = [lot(35, -15, 40, "805 EXAMPLE DRIVE")]
    for dwelling in (None, pdw.DEFAULT):
        service = Service([HOUSE, GARAGE], lots=lots)
        got = await run(service, parcels=[parcel_layer()], geocoder=geocoder, dwelling=dwelling)
        assert "parcel" not in got and "geocoder" not in got
        assert httpx.URL(PARCEL_URL).host not in service.hosts
    assert asked_geocoder == []
    # One carrying building off the pin's reach: the parcel tier's case, the same on or off.
    lone = [HOUSE, building(62, -6, 8, None)]
    results = []
    for dwelling in (None, pdw.DEFAULT):
        service = Service(lone, lots=lots)
        got = await run(service, pin=at(-60, 0), parcels=[parcel_layer()], dwelling=dwelling)
        assert service.wheres == [] and "dwelling" not in got
        results.append(without_sources(got))
    assert results[0] == results[1]


# ------------------------------------------------------------------ the pieces


def fp(area: float, east_m: float = 0.0, key: str | None = "k") -> pc.Footprint:
    side = math.sqrt(area)
    ring = tuple((x, y) for x, y in (tuple(p) for p in square(east_m, 0, side)))
    return pc.Footprint(ring=ring, area_m2=area, address_key=key)


def test_the_margin_is_inclusive_and_anything_under_it_refuses() -> None:
    assert pdw.pick([fp(350), fp(100, 30)]).footprint == fp(350)
    assert pdw.pick([fp(349.9), fp(100, 30)]).code == E.GEO_PIN_DWELLING_CLOSE
    custom = pdw.DwellingRule(min_ratio=2.0)
    assert pdw.pick([fp(200), fp(100, 30)], custom).footprint == fp(200)


def test_a_footprint_listed_twice_is_one_building() -> None:
    got = pdw.pick([fp(350), fp(100, 30), fp(100, 30)])
    assert len(got.candidates) == 2 and got.footprint == fp(350)
    assert pdw.carrying([fp(350), fp(350), fp(39, 60), fp(100, 30, "other")], "k") == [fp(350)]


def test_the_tier_needs_two_buildings() -> None:
    with pytest.raises(ValueError):
        pdw.pick([fp(350)])


def test_equal_areas_are_ordered_the_same_whatever_the_input_order() -> None:
    a, b = fp(100, 0), fp(100, 30)
    assert pdw.ordered([a, b]) == pdw.ordered([b, a])
    assert pdw.pick([a, b]).code == E.GEO_PIN_DWELLING_CLOSE


@pytest.mark.parametrize(
    ("number", "where"),
    [
        ("805", "PROP_ADDR LIKE '805 %'"),
        ("805a", "PROP_ADDR LIKE '805A %'"),
        ("12-14", "PROP_ADDR LIKE '12-14 %'"),
        ("N123", "PROP_ADDR LIKE 'N123 %'"),
        ("805' OR '1'='1", None),
        ("805%", None),
        ("805_", None),
        ("", None),
        ("-805", None),
    ],
)
def test_only_a_plain_house_number_reaches_the_query(number: str, where: str | None) -> None:
    assert pdw.number_where(number) == where


def test_the_second_read_reaches_every_building_the_layer_could_give_the_address() -> None:
    house, barn = fp(256, 0), fp(64, 30)
    centre, radius = pdw.second_read([house, barn])
    assert radius == pytest.approx(
        max(pc.ground_m(centre, p) for f in (house, barn) for p in f.ring) + pdw.SPREAD_M
    )
    far = fp(64, 900)
    assert pdw.second_read([house, far])[1] == pdw.READ_CAP_M


def test_the_tier_answers_only_the_refusal_for_several_carrying() -> None:
    refused = pc.Decision("refused", None, None, None, None, "x", E.GEO_PIN_NO_ADDRESS_POINT)
    two = [fp(256), fp(64, 30)]
    assert pdw.wants_dwelling(refused, None, two, "k")
    assert not pdw.wants_dwelling(refused, None, two[:1], "k")
    ambiguous = pc.AddressPoint(None, code=E.GEO_PIN_AMBIGUOUS)
    assert not pdw.wants_dwelling(refused, ambiguous, two, "k")
    other = pc.Decision("refused", None, None, None, None, "x", E.GEO_SOURCE_BAD_RESPONSE)
    assert not pdw.wants_dwelling(other, None, two, "k")
    tied = pc.Decision("on_building", "pin", two[0], (0.0, 0.0), 0.0)
    assert not pdw.wants_dwelling(tied, None, two, "k")


def test_the_setting_is_on_by_default() -> None:
    assert Settings(_env_file=None).capture_pin_dwelling is True  # EVAL_REPORT 194


async def test_the_worker_hands_the_rule_only_when_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from basis.capture import worker

    seen: list[Any] = []

    async def fake(*_a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw.get("dwelling"))
        return {"status": "refused"}

    monkeypatch.setattr(pc, "check_pin", fake)
    for on in (False, True):
        check, client = worker.pin_checker(Settings(_env_file=None, capture_pin_dwelling=on))
        assert check is not None and client is not None
        await check(LINE, LAT, LON)
        await client.aclose()
    assert seen == [None, pdw.DEFAULT]


async def test_every_check_the_tier_writes_reads_back_through_the_api() -> None:
    cases = [
        await run(Service([HOUSE, GARAGE])),  # tied, moved
        await run(Service([HOUSE, GARAGE]), pin=at(48, 2)),  # tied, on it
        await run(Service([HOUSE, TWIN])),  # close
        await run(Service([HOUSE, building(300, -6, 8)])),  # spread
        await run(Service([HOUSE, GARAGE], second_down=True)),  # unread
        await run(Service([HOUSE, GARAGE]), dwelling=None),  # off
    ]
    read = [PlacementCheckOut.model_validate({**c, "applied": False}) for c in cases]
    assert [r.by for r in read] == ["dwelling", "dwelling", None, None, None, None]
    assert [r.dwelling.code if r.dwelling else "off" for r in read] == [
        None,
        None,
        E.GEO_PIN_DWELLING_CLOSE,
        E.GEO_PIN_DWELLING_SPREAD,
        E.GEO_PIN_DWELLING_UNREAD,
        "off",
    ]
    # The response keeps every member the tier writes.
    assert read[0].dwelling is not None
    assert set(cases[0]["dwelling"]) == set(read[0].dwelling.model_dump())


async def test_the_first_read_asks_exactly_as_before() -> None:
    # The footprint query without a where clause carries no where parameter at all, so every
    # read the check made before this tier asks the same question (and replays the same cache).
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(handler)
    )
    try:
        await pc.footprints_near(client, at(0, 0))
        await pc.footprints_near(client, at(0, 0), 300.0, where="PROP_ADDR LIKE '805 %'")
    finally:
        await client.aclose()
    assert "where" not in seen[0].params
    assert seen[1].params["where"] == "PROP_ADDR LIKE '805 %'"
    assert seen[1].params["distance"] == "300.0"
