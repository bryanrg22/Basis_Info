"""The parcel tier of the placement check (``CAPTURE_PIN_PARCEL``, EVAL_REPORT 174;
:mod:`basis.geo.pin_parcel`).

Where the two records (the address point, the footprint's recorded address) refused for want
of a record, the one lot near the searched point whose site address is the typed one, and the
one building standing on it, tie the address. Every way it can fail leaves the refusal as it
was: no layer, no lot carrying the address, two lots, no building or two buildings on the lot,
a layer that does not answer. It never runs when a record named a building, when two places
carry the address (029), when the line has no house number, or with the setting off; with the
setting off the check is byte for byte the one before.
"""

from __future__ import annotations

import math
from typing import Any

import httpx
import pytest

from basis.api.schemas.property import PlacementCheckOut
from basis.capture.runner import CaptureOptions
from basis.config import Settings
from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import pin_parcel, registry, structures
from basis.geo.http import PoliteClient

LON, LAT = -78.78, 35.78
K_LAT = 6_371_008.8 * math.pi / 180
PARCEL_URL = "https://parcels.example.test/arcgis/rest/services/P/FeatureServer/0"
OTHER_URL = "https://other-parcels.example.test/arcgis/rest/services/P/FeatureServer/0"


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
    east_m: float, north_m: float, side_m: float, recorded: str | None = None
) -> dict[str, Any]:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"OCC_CLS": "Residential", "PROP_ADDR": recorded},
    }


def lot(
    east_m: float, north_m: float, side_m: float, address: str | None, pid: str
) -> dict[str, Any]:
    ring = square(east_m, north_m, side_m)
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"PARCELID": pid, "SITEADDR": address},
    }


def layer(url: str = PARCEL_URL, *, address: str | None = "SITEADDR", ident: str = "p") -> Any:
    fields: dict[str, Any] = {"id": "PARCELID"}
    if address is not None:
        fields["address"] = address
    return registry.Source.model_validate(
        {
            "id": f"test-parcels-{ident}",
            "kind": "parcels",
            "name": "test parcels",
            "states": ["NC"],
            "bbox": [-80.0, 35.0, -78.0, 36.5],
            "protocol": "arcgis-feature",
            "url": url,
            "terms_class": "public-domain",
            "terms_quote": "test",
            "terms_url": url,
            "credit": "test",
            "fields": fields,
        }
    )


# The house stands 40 to 52 m east of the searched point (beyond the check's reach of a
# building), a garage on the next lot; the house's own lot runs 35 to 60 m east.
HOUSE = building(40, -6, 12)
GARAGE = building(70, -6, 8)
HOUSE_LOT = lot(35, -15, 25, "805 EXAMPLE DRIVE", "A1")
NEXT_LOT = lot(62, -15, 25, "807 EXAMPLE DRIVE", "A2")
LINE = "805 Example Dr, Springfield, NC 00000"


class Service:
    """The footprints, the address points (none) and the parcel layers, scripted."""

    def __init__(
        self,
        footprints: list[dict[str, Any]],
        lots: list[dict[str, Any]],
        *,
        down: str | None = None,
        other_lots: list[dict[str, Any]] | None = None,
        points: list[dict[str, Any]] | None = None,
    ) -> None:
        self.footprints, self.lots, self.down = footprints, lots, down
        self.other_lots = other_lots or []
        self.points = points or []
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.asked.append(host)
        if host == self.down:
            return httpx.Response(503)
        if host == httpx.URL(PARCEL_URL).host:
            body = self.lots
        elif host == httpx.URL(OTHER_URL).host:
            body = self.other_lots
        elif host == httpx.URL(pc.NAD_URL).host:
            body = self.points
        else:
            body = self.footprints
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})


async def run(
    service: Service, address: str | None = LINE, pin: tuple[float, float] | None = None, **kw: Any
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
        "parcels": [layer()],
    }
    options.update(kw)
    try:
        return await pc.check_pin(client, address, pin or at(0, 0), **options)
    finally:
        await client.aclose()


def house_ring() -> list[list[float]]:
    return [[round(x, 7), round(y, 7)] for x, y in (tuple(p) for p in square(40, -6, 12))]


# ------------------------------------------------------------------ the tier ties


async def test_the_one_building_on_the_one_lot_carrying_the_address_is_named() -> None:
    got = await run(Service([HOUSE, GARAGE], [HOUSE_LOT, NEXT_LOT]))
    assert got["status"] == "moved" and got["by"] == "parcel"
    assert got["building"]["outline"] == house_ring()
    assert pc.inside(got["point"], [tuple(p) for p in square(40, -6, 12)])
    assert got["code"] is None and got["why"] is None
    assert got["parcel"] == {
        "tied": True,
        "source": "test-parcels-p",
        "parcel_id": "A1",
        "lots": 1,
        "buildings": 1,
        "why": None,
        "match": "exact",
    }
    assert ("test-parcels-p", "ok") in [(s["source"], s["status"]) for s in got["sources"]]


async def test_a_pin_already_on_that_building_stays_exactly() -> None:
    pin = at(46, 0)
    got = await run(Service([HOUSE, GARAGE], [HOUSE_LOT]), pin=pin)
    assert got["status"] == "on_building" and got["by"] == "parcel"
    assert got["point"] == [round(v, 7) for v in pin] and got["moved_m"] == 0.0


async def test_a_pin_on_a_building_no_record_names_is_moved_and_the_disagreement_kept() -> None:
    # The pin sits on the garage (code 028 without the tier); the lot names the house.
    got_off = await run(Service([HOUSE, GARAGE], [HOUSE_LOT]), pin=at(74, -2), parcels=None)
    assert got_off["status"] == "refused" and got_off["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    got = await run(Service([HOUSE, GARAGE], [HOUSE_LOT]), pin=at(74, -2))
    assert got["status"] == "moved" and got["by"] == "parcel"
    assert got["disagreement"] == "the search's pin is on another building"


async def test_spellings_of_the_lot_address_compare_as_the_check_compares() -> None:
    spelled = lot(35, -15, 25, "805 EXAMPLE DR", "A1")
    got = await run(Service([HOUSE], [spelled]), address="805 Example Drive, Springfield")
    assert got["by"] == "parcel"


async def test_a_lot_reaching_past_the_footprints_read_reads_its_own() -> None:
    # The pin is 150 m from a large lot: the check's 100 m read does not reach its building.
    far_house = building(150, -6, 14)
    far_lot = lot(130, -30, 60, "805 EXAMPLE DRIVE", "B1")
    service = Service([far_house], [far_lot])
    got = await run(service)
    assert got["by"] == "parcel"
    assert service.asked.count(httpx.URL(structures.URL).host) == 2


# ------------------------------------------------------------------ the tier ties nothing


@pytest.mark.parametrize(
    ("footprints", "lots", "why"),
    [
        ([HOUSE], [NEXT_LOT], "no lot within 200 m carries the typed address"),
        (
            [HOUSE],
            [HOUSE_LOT, lot(200, 0, 20, "805 Example Dr", "Z9")],
            "2 lots carry the typed address",
        ),
        ([building(40, -6, 12), building(52.5, 5, 7)], [HOUSE_LOT], "2 buildings stand on"),
        ([GARAGE], [HOUSE_LOT], "no building on record stands on the lot"),
        ([HOUSE, building(37, -14, 5)], [HOUSE_LOT], None),  # a 25 m2 shed is not a building
    ],
)
async def test_what_the_lots_do_not_settle_leaves_the_refusal(
    footprints: list[dict[str, Any]], lots: list[dict[str, Any]], why: str | None
) -> None:
    got = await run(Service(footprints, lots))
    if why is None:
        assert got["by"] == "parcel"
        return
    assert got["status"] == "refused" and got["by"] is None
    assert got["code"] == E.GEO_PIN_OFF_BUILDING and got["point"] is None
    assert got["parcel"]["tied"] is False and why in got["parcel"]["why"]


async def test_a_layer_that_does_not_answer_is_recorded_and_the_refusal_stands() -> None:
    got = await run(Service([HOUSE], [HOUSE_LOT], down=httpx.URL(PARCEL_URL).host))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_OFF_BUILDING
    assert ("test-parcels-p", "failed") in [(s["source"], s["status"]) for s in got["sources"]]
    assert got["parcel"]["tied"] is False


async def test_no_layer_with_addresses_covers_the_point() -> None:
    far = layer(ident="far").model_copy(update={"bbox": (-120.0, 40.0, -119.0, 41.0)})
    got = await run(Service([HOUSE], [HOUSE_LOT]), parcels=[far, layer(address=None)])
    assert got["status"] == "refused"
    assert got["parcel"]["why"] == "no open parcel layer with site addresses covers the point"


async def test_a_layer_with_nothing_here_hands_on_to_the_next() -> None:
    service = Service([HOUSE], [], other_lots=[HOUSE_LOT])
    got = await run(service, parcels=[layer(), layer(OTHER_URL, ident="o")])
    assert got["by"] == "parcel" and got["parcel"]["source"] == "test-parcels-o"


# ------------------------------------------------------------------ when it does not run


async def test_off_the_check_is_the_one_before() -> None:
    service = Service([HOUSE, GARAGE], [HOUSE_LOT])
    got = await run(service, parcels=None)
    assert "parcel" not in got and got["status"] == "refused"
    assert httpx.URL(PARCEL_URL).host not in service.asked
    plain = await run(Service([HOUSE, GARAGE], [HOUSE_LOT]), parcels=None)
    assert {k: v for k, v in plain.items() if k != "sources"} == {
        k: v for k, v in got.items() if k != "sources"
    }


async def test_a_building_a_record_named_is_never_asked_about() -> None:
    service = Service([HOUSE, GARAGE], [HOUSE_LOT], points=[nad_point(45, 0)])
    got = await run(service)
    assert got["by"] == "address_point" and "parcel" not in got
    assert httpx.URL(PARCEL_URL).host not in service.asked


async def test_two_footprints_recording_the_address_are_not_the_tiers_to_settle() -> None:
    # Records that disagree (EVAL_REPORT 140.9's two Florida lots) stay refused, even where
    # only one of the two stands on the lot carrying the address.
    twins = [building(40, -6, 12, "805 EXAMPLE DR"), building(70, -6, 12, "805 EXAMPLE DR")]
    service = Service(twins, [HOUSE_LOT])
    got = await run(service, pin=at(56, 30))
    assert got["status"] == "refused" and "parcel" not in got
    assert httpx.URL(PARCEL_URL).host not in service.asked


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


async def test_two_address_points_carrying_the_address_are_not_the_tiers_to_settle() -> None:
    # The address points' 029 falls through to the footprints, which refuse (030); the lot
    # is still not asked: two places on record carry the address.
    service = Service([HOUSE, GARAGE], [HOUSE_LOT], points=[nad_point(45, 0), nad_point(160, 90)])
    got = await run(service)
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_OFF_BUILDING
    assert got["address_point"]["places"] == 2
    assert "parcel" not in got and httpx.URL(PARCEL_URL).host not in service.asked


async def test_a_line_without_a_house_number_asks_no_lot() -> None:
    service = Service([HOUSE], [HOUSE_LOT])
    got = await run(service, address="PO Box 12, Springfield, NC")
    assert got["status"] == "refused" and "parcel" not in got
    assert httpx.URL(PARCEL_URL).host not in service.asked


# ------------------------------------------------------------------ the pieces


def test_a_lot_split_into_two_features_is_one_lot() -> None:
    twice = [HOUSE_LOT, HOUSE_LOT, NEXT_LOT]
    key = pc.address_key("805", "Example Drive")
    assert len(pin_parcel.lots_carrying(twice, "SITEADDR", key)) == 1
    assert pin_parcel.lot_key(None) is None and pin_parcel.lot_key("EXAMPLE DRIVE") is None


def test_a_building_across_the_lot_line_stands_where_its_middle_is() -> None:
    across = pc.Footprint(tuple(tuple(p) for p in square(55, -6, 10)), 100.0)  # type: ignore[misc]
    inside_lot = pc.Footprint(tuple(tuple(p) for p in square(38, -6, 10)), 100.0)  # type: ignore[misc]
    got = pin_parcel.buildings_on([across, inside_lot], HOUSE_LOT)
    assert got == [inside_lot]


def test_the_tier_answers_only_for_want_of_a_record() -> None:
    assert frozenset({E.GEO_PIN_NO_ADDRESS_POINT, E.GEO_PIN_OFF_BUILDING}) == pin_parcel.ANSWERS
    assert E.GEO_PIN_AMBIGUOUS not in pin_parcel.ANSWERS


def test_the_setting_is_on_by_default() -> None:
    settings = Settings(_env_file=None)
    assert settings.capture_pin_parcel is True  # EVAL_REPORT 194
    assert CaptureOptions.of(settings).pin_check == "move"  # the check itself is unchanged


async def test_the_worker_hands_the_registrys_layers_only_when_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from basis.capture import worker

    seen: list[Any] = []

    async def fake(*_a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw.get("parcels"))
        return {"status": "refused"}

    monkeypatch.setattr(pc, "check_pin", fake)
    for on in (False, True):
        settings = Settings(_env_file=None, capture_pin_parcel=on)
        check, client = worker.pin_checker(settings)
        assert check is not None and client is not None
        await check("805 Example Dr", LAT, LON)
        await client.aclose()
    assert seen[0] is None
    assert seen[1] and all(s.kind == "parcels" for s in seen[1] if s.kind == "parcels")
    assert any(s.kind == "parcels" and s.fields and s.fields.address for s in seen[1])


async def test_every_check_the_tier_writes_reads_back_through_the_api() -> None:
    # A stored check the response model refused would make GET .../property a 500.
    cases = [
        await run(Service([HOUSE, GARAGE], [HOUSE_LOT, NEXT_LOT])),  # tied, moved
        await run(Service([HOUSE, GARAGE], [HOUSE_LOT]), pin=at(46, 0)),  # tied, on it
        await run(Service([HOUSE], [NEXT_LOT])),  # not tied
        await run(Service([HOUSE], [HOUSE_LOT], down=httpx.URL(PARCEL_URL).host)),
        await run(Service([HOUSE], [HOUSE_LOT]), parcels=None),  # off
    ]
    # The runner adds `applied` before it stores the check (basis.capture.runner).
    read = [PlacementCheckOut.model_validate({**c, "applied": False}) for c in cases]
    assert [r.by for r in read] == ["parcel", "parcel", None, None, None]
    assert read[0].parcel is not None and read[0].parcel.parcel_id == "A1"
    assert read[2].parcel is not None and read[2].parcel.tied is False
    assert read[4].parcel is None


async def test_address_points_that_do_not_answer_leave_the_lot_to_answer() -> None:
    # The footprints alone refused; the lot is a record of its own and still asked.
    got = await run(Service([HOUSE, GARAGE], [HOUSE_LOT], down=httpx.URL(pc.NAD_URL).host))
    assert ("us-nad-address-points", "failed") in [
        (s["source"], s["status"]) for s in got["sources"]
    ]
    assert got["by"] == "parcel"


# ------------------------------------------------------------------ how a lot's address matches


@pytest.mark.parametrize(
    ("typed", "recorded", "holds"),
    [
        ("351", "351-353", True),
        ("353", "351-353", True),
        ("2350", "2350/2352", True),
        ("2352", "2350 / 2352", True),
        ("355", "351-355", True),  # between, same side
        ("352", "351-353", False),  # between, the other side of the street
        ("349", "351-353", False),
        ("101", "101-34", False),  # Queens: a hyphenated house number, not a range
        ("10", "10-50", False),  # a span wider than a range of one building
        ("351A", "351-353", False),
        ("351", "351", False),  # not a range: the exact comparison answers that
    ],
)
def test_a_range_or_pair_of_numbers_on_the_roll(typed: str, recorded: str, holds: bool) -> None:
    assert pin_parcel.number_in_range(typed, recorded) is holds


def test_the_lot_matches_exactly_first_then_without_directions_then_by_range() -> None:
    key = pc.address_key("52", "North Market Street")
    exact = lot(35, -15, 25, "52 N MARKET ST", "E")
    dropped = lot(62, -15, 25, "52 MARKET ST", "D")
    ranged = lot(90, -15, 25, "50-52 N MARKET ST", "R")
    assert pin_parcel.match_lots([dropped, ranged, exact], "SITEADDR", key) == ([exact], "exact")
    assert pin_parcel.match_lots([ranged, dropped], "SITEADDR", key) == (
        [dropped],
        "direction_dropped",
    )
    assert pin_parcel.match_lots([ranged], "SITEADDR", key) == ([ranged], "number_range")
    other = lot(90, -15, 25, "52 S MARKET ST", "S")  # the other half: never dropped onto
    assert pin_parcel.match_lots([other], "SITEADDR", key) == ([], None)
    assert pin_parcel.match_lots([lot(0, 0, 9, "54 N MARKET ST", "X")], "SITEADDR", key) == (
        [],
        None,
    )


async def test_a_roll_without_the_direction_still_ties_and_says_so() -> None:
    dropped = lot(35, -15, 25, "805 EXAMPLE DRIVE", "A1")
    got = await run(Service([HOUSE, GARAGE], [dropped]), address="805 W Example Dr, Springfield")
    assert got["by"] == "parcel" and got["parcel"]["match"] == "direction_dropped"


async def test_a_roll_naming_a_range_still_ties_and_says_so() -> None:
    ranged = lot(35, -15, 25, "803-805 EXAMPLE DRIVE", "A1")
    got = await run(Service([HOUSE, GARAGE], [ranged]))
    assert got["by"] == "parcel" and got["parcel"]["match"] == "number_range"


async def test_two_halves_without_the_direction_are_two_lots() -> None:
    east = lot(35, -15, 25, "805 E EXAMPLE DRIVE", "A1")
    west = lot(62, -15, 25, "805 W EXAMPLE DRIVE", "A2")
    got = await run(Service([HOUSE, GARAGE], [east, west]), address="805 Example Dr, Springfield")
    assert got["status"] == "refused" and got["parcel"]["lots"] == 2
    assert got["parcel"]["match"] == "direction_dropped"
