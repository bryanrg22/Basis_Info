"""Tie a typed address to one building (EVAL_REPORT 140; :mod:`basis.geo.pin_check`).

**Spellings** (:func:`address_key`): two spellings of one address compare equal after USPS
Publication 28's abbreviations (suffixes, directionals, ordinals, route names, a leading Saint);
a direction that is the street's name stays; a unit is dropped; East and West halves differ
until the direction is dropped on purpose. A post office box or a rural route box has no
building number (:func:`split_line` returns nothing).

**The address point** (:func:`pick_address_point`): the one place carrying the typed number and
street; unit records within 30 m are one place; a direction typed that matches none falls back
to the street without directions and is refused when that leaves two places (East and West
halves); nothing carrying the address is its own refusal. :func:`address_point` sends the
number and the radius around the first pin, and a service that answers badly is a
:class:`SourceError`.

**The building at a point** (:func:`pick_building`): the footprint holding it (the smallest
where they overlap), else the nearest within the radius, refused when another is within the
margin or none is near; sheds under 40 m2 are not buildings.
"""

from __future__ import annotations

import json
import math
from typing import Any

import httpx
import pytest

from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo.http import PoliteClient, SourceError

LON, LAT = -78.78, 35.78
K_LAT = 6_371_008.8 * math.pi / 180


def at(east_m: float, north_m: float) -> tuple[float, float]:
    k = K_LAT * math.cos(math.radians(LAT))
    return (LON + east_m / k, LAT + north_m / K_LAT)


def square(east_m: float, north_m: float, side_m: float) -> tuple[tuple[float, float], ...]:
    return (
        at(east_m, north_m),
        at(east_m + side_m, north_m),
        at(east_m + side_m, north_m + side_m),
        at(east_m, north_m + side_m),
    )


def fp(east_m: float, north_m: float, side_m: float, key: str | None = None) -> pc.Footprint:
    return pc.Footprint(square(east_m, north_m, side_m), side_m * side_m, key)


def nad(
    number: str, street: str, east_m: float, north_m: float, unit: str | None = None
) -> dict[str, Any]:
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": list(at(east_m, north_m))},
        "properties": {
            "AddNo_Full": number,
            "StNam_Full": street,
            "Unit": unit,
            "Placement": "Structure - Rooftop",
        },
    }


# ------------------------------------------------------------------ spellings


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (("805", "Example Drive"), ("805", "EXAMPLE DR")),
        (("4401", "Sample Street"), ("4401", "sample st.")),
        (("815", "East 26th Avenue"), ("815", "E 26TH AVE")),
        (("12", "Fifth Avenue"), ("12", "5th Ave")),
        (("9", "Main Street Northwest"), ("9", "Main St NW")),
        (("1639", "Saint Example Avenue"), ("1639", "St Example Ave")),
        (("3", "Highway 12"), ("3", "Hwy 12")),
        (("77", "County Road 5"), ("77", "CR 5")),
        (("1", "North Avenue"), ("1", "N Ave")),
        (("12a", "Elm St"), ("12A", "Elm Street")),
    ],
)
def test_two_spellings_of_one_address_compare_equal(a: tuple[str, str], b: tuple[str, str]) -> None:
    assert pc.address_key(*a) == pc.address_key(*b)


def test_east_and_west_halves_differ_until_the_direction_is_dropped() -> None:
    east, west = (
        pc.address_key("56", "East Lakeview Road"),
        pc.address_key("56", "West Lakeview Road"),
    )
    assert east != west
    assert pc.address_key("56", "East Lakeview Road", directions=False) == pc.address_key(
        "56", "Lakeview Rd", directions=False
    )


def test_a_direction_that_is_the_name_is_kept() -> None:
    assert pc.street_key("West Street") == "W ST"
    assert pc.street_key("West Street", directions=False) == "W ST"
    assert pc.street_key("Avenue H") == "AVENUE H"


def test_different_streets_and_numbers_stay_apart() -> None:
    assert pc.address_key("805", "Example Drive") != pc.address_key("807", "Example Drive")
    assert pc.address_key("805", "Example Drive") != pc.address_key("805", "Example Court")


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("805 Example Dr Apt 3, Springfield, NC 00000", ("805", "EXAMPLE DR")),
        ("805 Example Dr #3, Springfield, NC", ("805", "EXAMPLE DR")),
        ("805 EXAMPLE DR", ("805", "EXAMPLE DR")),
        ("PO Box 1234, Springfield, NC 00000", None),
        ("P.O. Box 12", None),
        ("RR 2 Box 15, Springfield, NC", None),
        ("Rural Route 2, Springfield", None),
        ("Springfield Town Hall, Springfield, NC", None),
        ("", None),
    ],
)
def test_the_number_and_street_of_a_line(line: str, expected: tuple[str, str] | None) -> None:
    assert pc.split_line(line) == expected


def test_a_unit_is_noticed() -> None:
    assert pc.has_unit("805 Example Dr Apt 3, Springfield")
    assert not pc.has_unit("805 Example Dr, Springfield")


# ------------------------------------------------------------------ the address point


def test_the_one_place_carrying_the_address_is_taken() -> None:
    got = pc.pick_address_point(
        [
            nad("805", "Example Drive", 0, 0),
            nad("805", "Ralph Drive", 300, 0),
            nad("807", "Example Drive", 20, 0),
        ],
        "805",
        "Example Dr",
    )
    assert got.point == pytest.approx(at(0, 0)) and got.code is None and got.candidates == 1
    assert got.placement == "Structure - Rooftop" and not got.direction_dropped


def test_unit_records_on_one_building_are_one_place_and_the_whole_address_wins() -> None:
    got = pc.pick_address_point(
        [
            nad("10", "Oak St", 1, 1, unit="Apt 1"),
            nad("10", "Oak St", 0, 0),
            nad("10", "Oak St", 5, 5, unit="Apt 2"),
        ],
        "10",
        "Oak Street",
    )
    assert got.point == pytest.approx(at(0, 0)) and got.candidates == 1


def test_only_unit_records_give_their_mean() -> None:
    got = pc.pick_address_point(
        [nad("10", "Oak St", 0, 0, unit="1"), nad("10", "Oak St", 10, 0, unit="2")], "10", "Oak St"
    )
    assert got.point is not None
    assert got.point[0] == pytest.approx(at(5, 0)[0]) and got.point[1] == pytest.approx(LAT)


def test_two_places_with_the_address_are_refused() -> None:
    got = pc.pick_address_point(
        [nad("5", "Main St", 0, 0), nad("5", "Main St", 600, 0)], "5", "Main Street"
    )
    assert got.point is None and got.code == E.GEO_PIN_AMBIGUOUS and got.candidates == 2


def test_a_dropped_direction_matches_a_single_half_and_refuses_two() -> None:
    one = pc.pick_address_point([nad("56", "West Lakeview Road", 0, 0)], "56", "Lakeview Road")
    assert one.point is not None and one.direction_dropped
    two = pc.pick_address_point(
        [nad("56", "West Lakeview Road", 0, 0), nad("56", "East Lakeview Road", 400, 0)],
        "56",
        "Lakeview Road",
    )
    assert two.point is None and two.code == E.GEO_PIN_AMBIGUOUS and two.direction_dropped
    typed = pc.pick_address_point(
        [nad("56", "West Lakeview Road", 0, 0), nad("56", "East Lakeview Road", 400, 0)],
        "56",
        "W Lakeview Rd",
    )
    assert typed.point == pytest.approx(at(0, 0)) and not typed.direction_dropped


@pytest.mark.parametrize(
    ("a", "b", "apart"),
    [
        ("LAKEVIEW RD", "LAKVEIEW RD", True),  # two neighbours swapped
        ("LAKEVIEW RD", "LAKEVEW RD", True),  # one dropped
        ("LAKEVIEW RD", "LAKEVIIEW RD", True),  # one added
        ("LAKEVIEW RD", "LAKEVIEX RD", True),  # one changed
        ("LAKEVIEW RD", "LAKEVIEW RD", False),  # the same
        ("LAKEVIEW RD", "LKAEVEIW RD", False),  # two slips
        ("LAKEVIEW RD", "LAKEVIEW RDXX", False),
        ("AB", "BA", True),
    ],
)
def test_one_typing_slip_apart(a: str, b: str, apart: bool) -> None:
    assert pc.one_edit_apart(a, b) is apart and pc.one_edit_apart(b, a) is apart


def test_a_typing_slip_in_the_street_matches_the_one_place_near_carrying_it() -> None:
    """Section 140.5: a swapped letter (59 lines answered by the Census) was refused 53 times
    before; one slip is forgiven where a single place near carries the number."""
    slip = pc.pick_address_point([nad("56", "Lakeview Road", 0, 0)], "56", "Lakveiew Road")
    assert slip.point == pytest.approx(at(0, 0)) and slip.spelling_close
    assert not slip.direction_dropped
    two = pc.pick_address_point(
        [nad("56", "Hillcrest Road", 0, 0), nad("56", "Hillcress Road", 300, 0)],
        "56",
        "Hillcresf Road",  # one slip from each
    )
    assert two.point is None and two.code == E.GEO_PIN_AMBIGUOUS and two.spelling_close
    # The street as typed wins over a near spelling.
    exact = pc.pick_address_point(
        [nad("56", "Lakeview Road", 0, 0), nad("56", "Lakevie Road", 300, 0)],
        "56",
        "Lakeview Road",
    )
    assert exact.point == pytest.approx(at(0, 0)) and not exact.spelling_close
    # A short name is not forgiven (Oak St and Oat St are two streets), nor another number.
    short = pc.pick_address_point([nad("5", "Oat St", 0, 0)], "5", "Oak St")
    assert short.point is None and short.code == E.GEO_PIN_NO_ADDRESS_POINT
    other = pc.pick_address_point([nad("57", "Lakeview Road", 0, 0)], "56", "Lakveiew Road")
    assert other.point is None


def test_nothing_carrying_the_address_and_malformed_features() -> None:
    got = pc.pick_address_point(
        [
            nad("807", "Example Drive", 0, 0),
            {"geometry": None, "properties": {}},
            {"properties": {"AddNo_Full": "805"}},
        ],
        "805",
        "Example Drive",
    )
    assert got.point is None and got.code == E.GEO_PIN_NO_ADDRESS_POINT


async def test_the_query_sends_the_number_and_radius_and_reads_the_answer() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"type": "FeatureCollection", "features": [nad("805", "Example Drive", 0, 0)]},
        )

    client = PoliteClient(host_interval_s=0, transport=httpx.MockTransport(answer))
    try:
        got = await pc.address_point(client, "805", "Example Dr", at(40, 0))
    finally:
        await client.aclose()
    assert got.point == pytest.approx(at(0, 0))
    params = seen[0].url.params
    assert params["where"] == "Add_Number = 805" and params["distance"] == "1000.0"
    assert params["geometry"] == f"{at(40, 0)[0]},{at(40, 0)[1]}" and params["f"] == "geojson"


@pytest.mark.parametrize(
    ("number", "where"),
    [
        ("805", "Add_Number = 805"),
        ("12A", "Add_Number = 12"),
        ("101-34", "Add_Number IN (34, 101)"),
        ("89-40", "Add_Number IN (40, 89)"),
        ("PO Box", None),
    ],
)
def test_the_number_clause_asks_for_every_run_of_digits(number: str, where: str | None) -> None:
    assert pc.number_where(number) == where


async def test_a_hyphenated_number_finds_the_point_stored_with_a_prefix() -> None:
    """Queens' "101-34 104 Street": the address points keep "101-" as a prefix and 34 as the
    number. Asked for 101 alone, the service answered nothing that matched (EVAL_REPORT
    140.5); the record now comes back and the full number picks it, not 101-32 beside it."""

    def answer(request: httpx.Request) -> httpx.Response:
        asked = request.url.params["where"]
        features = [nad("101-32", "104 Street", 0, 10), nad("101-34", "104 Street", 0, 20)]
        body = features if "34" in asked else []
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})

    client = PoliteClient(host_interval_s=0, transport=httpx.MockTransport(answer))
    try:
        got = await pc.address_point(client, "101-34", "104 Street", at(0, 0))
    finally:
        await client.aclose()
    assert got.point == pytest.approx(at(0, 20)) and got.candidates == 1


async def test_no_house_number_asks_nothing() -> None:
    client = PoliteClient(
        host_interval_s=0, transport=httpx.MockTransport(lambda r: httpx.Response(500))
    )
    try:
        got = await pc.address_point(client, "PO Box", "1234", at(0, 0))
    finally:
        await client.aclose()
    assert got.point is None and got.code == E.GEO_PIN_NO_ADDRESS_POINT and client.requests == 0


@pytest.mark.parametrize("body", [{"error": {"code": 400}}, {"type": "FeatureCollection"}, ["x"]])
async def test_a_bad_answer_is_a_source_error(body: Any) -> None:
    client = PoliteClient(
        host_interval_s=0,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=json.dumps(body))),
    )
    try:
        with pytest.raises(SourceError) as raised:
            await pc.address_point(client, "805", "Example Dr", at(0, 0))
    finally:
        await client.aclose()
    assert raised.value.code == E.GEO_SOURCE_BAD_RESPONSE


# ------------------------------------------------------------------ the building at a point


def test_the_footprint_holding_the_point_wins_and_the_smallest_where_they_overlap() -> None:
    big, small, far = fp(-20, -20, 40), fp(-5, -5, 10), fp(60, 0, 12)
    got = pc.pick_building([big, small, far], at(0, 0), radius_m=0, margin_m=0)
    assert got.footprint is small and got.distance_m == 0.0


def test_off_every_footprint_the_nearest_within_the_radius() -> None:
    near, farther = fp(8, -5, 10), fp(-30, -5, 10)
    got = pc.pick_building([farther, near], at(0, 0), radius_m=10, margin_m=3)
    assert got.footprint is near and got.distance_m == pytest.approx(8, abs=0.05)
    assert got.runner_up_m == pytest.approx(20, abs=0.05)


def test_beyond_the_radius_nothing_is_picked() -> None:
    got = pc.pick_building([fp(25, -5, 10)], at(0, 0), radius_m=20, margin_m=3)
    assert got.footprint is None and got.code == E.GEO_PIN_OFF_BUILDING
    assert got.distance_m == pytest.approx(25, abs=0.05)
    hold_only = pc.pick_building([fp(1, -5, 10)], at(0, 0), radius_m=0, margin_m=0)
    assert hold_only.footprint is None and hold_only.code == E.GEO_PIN_OFF_BUILDING


def test_two_buildings_about_as_near_are_refused() -> None:
    a, b = fp(6, -5, 10), fp(-16, -5, 10)  # 6 m east, 6 m west of the point
    got = pc.pick_building([a, b], at(0, 0), radius_m=20, margin_m=3)
    assert got.footprint is None and got.code == E.GEO_PIN_AMBIGUOUS
    assert pc.pick_building([a, b], at(0, 0), radius_m=20, margin_m=0).footprint is a


def test_a_shed_is_not_a_building_and_nothing_near_is_refused() -> None:
    shed = fp(-2, -2, 5)  # 25 m2, holds the point
    house = fp(8, -5, 10)
    assert pc.pick_building([shed, house], at(0, 0), radius_m=10, margin_m=3).footprint is house
    empty = pc.pick_building([], at(0, 0), radius_m=10, margin_m=3)
    assert empty.footprint is None and empty.code == E.GEO_PIN_OFF_BUILDING


def test_the_interior_point_is_the_centroid_or_inside_an_l_shape() -> None:
    sq = square(0, 0, 10)
    c = pc.interior_point(sq)
    assert c == pytest.approx(at(5, 5), abs=1e-9)
    ell = (at(0, 0), at(20, 0), at(20, 4), at(4, 4), at(4, 20), at(0, 20))
    q = pc.interior_point(ell)
    assert pc.inside(q, ell)


# ------------------------------------------------------------------ the decision


def keyed(east_m: float, north_m: float, side_m: float, line: str | None) -> pc.Footprint:
    parts = None if line is None else pc.split_line(line)
    return pc.Footprint(
        square(east_m, north_m, side_m),
        side_m * side_m,
        None if parts is None else pc.address_key(*parts),
    )


def point_at(east_m: float, north_m: float) -> pc.AddressPoint:
    return pc.AddressPoint(at(east_m, north_m), None, None, "Structure - Rooftop", 1, False)


HOUSE = keyed(20, -5, 12, "805 Example Dr")  # 20 to 32 m east of the origin
NEIGHBOUR = keyed(-14, -5, 12, "807 Example Dr")  # 2 to 14 m west
KEY = pc.address_key("805", "Example Dr")


def test_the_address_point_names_the_building_and_the_pin_moves_onto_it() -> None:
    got = pc.decide(at(0, 0), [HOUSE, NEIGHBOUR], KEY, point_at(26, 1), radius_m=10, margin_m=3)
    assert got.status == "moved" and got.by == "address_point" and got.footprint is HOUSE
    assert got.point is not None and pc.inside(got.point, HOUSE.ring)
    assert got.moved_m == pytest.approx(26, abs=0.5)
    assert got.disagreement is None


def test_a_pin_on_the_neighbour_is_moved_and_the_disagreement_kept() -> None:
    got = pc.decide(at(-8, 0), [HOUSE, NEIGHBOUR], KEY, point_at(26, 1), radius_m=10, margin_m=3)
    assert got.status == "moved" and got.footprint is HOUSE
    assert got.disagreement == "the search's pin is on another building"


def test_a_pin_already_on_the_named_building_stays_exactly() -> None:
    got = pc.decide(at(22, 0), [HOUSE, NEIGHBOUR], KEY, point_at(26, 1), radius_m=10, margin_m=3)
    assert got.status == "on_building" and got.point == at(22, 0) and got.moved_m == 0.0


def test_the_recorded_address_names_the_building_when_no_point_does() -> None:
    got = pc.decide(at(0, 0), [HOUSE, NEIGHBOUR], KEY, None, radius_m=10, margin_m=3)
    assert got.status == "moved" and got.by == "recorded_address" and got.footprint is HOUSE
    two = keyed(60, -5, 12, "805 Example Dr")
    split = pc.decide(at(0, 0), [HOUSE, two], KEY, None, radius_m=0, margin_m=3)
    assert split.status == "refused" and split.footprint is None  # two records: not guessed


def test_several_footprints_carrying_the_address_are_named_as_the_reason() -> None:
    """EVAL_REPORT 177 (fl1): three footprints recorded the typed address and the refusal read
    "nothing on record ties": the reason now says the records disagree; the code is unchanged."""
    two = keyed(60, -5, 12, "805 Example Dr")
    on = pc.decide(at(25, 0), [HOUSE, two], KEY, None, radius_m=0, margin_m=3, use_pin=False)
    assert on.status == "refused" and on.code == E.GEO_PIN_NO_ADDRESS_POINT
    assert on.why == "2 buildings on record carry the typed address and nothing says which"
    off = pc.decide(at(0, 0), [HOUSE, two], KEY, None, radius_m=0, margin_m=3, use_pin=False)
    assert off.code == E.GEO_PIN_OFF_BUILDING and off.why is not None
    assert off.why.startswith("2 buildings on record carry")
    # One footprint carrying it ties; none carrying it keeps the old reason.
    lone = pc.decide(at(25, 0), [HOUSE], None, None, radius_m=0, margin_m=3, use_pin=False)
    assert lone.why == "nothing on record ties the typed address to a building near the point"


def test_an_address_point_off_every_building_falls_to_the_record_then_the_pin() -> None:
    lot = point_at(50, 40)  # a "Site" point in the yard, far from any footprint
    got = pc.decide(at(0, 0), [HOUSE, NEIGHBOUR], KEY, lot, radius_m=10, margin_m=3)
    assert got.by == "recorded_address"
    # Nothing else on record: the pin's own nearest building (2 m, the next 20 m away).
    off = pc.decide(at(0, 0), [HOUSE, NEIGHBOUR], None, lot, radius_m=10, margin_m=3)
    assert off.status == "moved" and off.by == "pin" and off.footprint is NEIGHBOUR
    below = keyed(-14, -30, 12, None)  # 6.5 m below the pin, as the neighbour is above it
    tie = pc.decide(at(-8, -11.5), [HOUSE, NEIGHBOUR, below], None, lot, radius_m=10, margin_m=3)
    assert tie.status == "refused" and tie.code == E.GEO_PIN_AMBIGUOUS


def test_with_nothing_on_record_the_pin_snaps_only_to_a_lone_near_building() -> None:
    lone = pc.decide(at(0, 0), [HOUSE], None, None, radius_m=30, margin_m=3)
    assert lone.status == "moved" and lone.by == "pin" and lone.footprint is HOUSE
    near = pc.decide(at(0, 0), [HOUSE], None, None, radius_m=10, margin_m=3)
    assert near.status == "refused" and near.code == E.GEO_PIN_OFF_BUILDING
    on = pc.decide(at(25, 0), [HOUSE], None, None, radius_m=10, margin_m=3)
    assert on.status == "on_building" and on.by == "pin" and on.point == at(25, 0)


def test_the_product_never_ties_a_building_by_the_pin_alone() -> None:
    """Section 140.4: by position alone the pin named the house 0 times and another building
    2 times (inside one) and 5 times (within 10 m), so the product refuses instead."""
    assert pc.PIN_DECIDES is False and pc.PIN_RADIUS_M == 0.0
    on = pc.decide(at(25, 0), [HOUSE], None, None, radius_m=0, margin_m=3, use_pin=False)
    assert on.status == "refused" and on.code == E.GEO_PIN_NO_ADDRESS_POINT
    assert on.point is None and on.footprint is None
    off = pc.decide(at(0, 0), [HOUSE], None, None, radius_m=0, margin_m=3, use_pin=False)
    assert off.status == "refused" and off.code == E.GEO_PIN_OFF_BUILDING
    # A record still ties the building, whatever the pin is on.
    tied = pc.decide(
        at(22, 0), [HOUSE, NEIGHBOUR], KEY, point_at(26, 1), radius_m=0, margin_m=3, use_pin=False
    )
    assert tied.status == "on_building" and tied.by == "address_point"


def test_an_address_point_in_the_yard_reaches_its_building_only_with_the_radius() -> None:
    yard = point_at(35, 1)  # 3 m east of the house, in its yard
    reach = pc.decide(at(0, 0), [HOUSE, NEIGHBOUR], None, yard, radius_m=0, margin_m=3)
    assert reach.by == "address_point" and reach.footprint is HOUSE
    strict = pc.decide(
        at(0, 0),
        [HOUSE, NEIGHBOUR],
        None,
        yard,
        radius_m=0,
        margin_m=3,
        use_pin=False,
        point_radius_m=0,
        point_margin_m=0,
    )
    assert strict.status == "refused" and strict.footprint is None


def test_the_records_can_be_switched_off() -> None:
    got = pc.decide(
        at(0, 0),
        [HOUSE, NEIGHBOUR],
        KEY,
        point_at(26, 1),
        radius_m=10,
        margin_m=0,
        use_address_point=False,
        use_recorded_address=False,
    )
    assert got.by == "pin" and got.footprint is NEIGHBOUR


# ------------------------------------------------------------------ the check, end to end


def feature_of(fp: pc.Footprint, recorded: str | None) -> dict[str, Any]:
    ring = [list(p) for p in fp.ring]
    return {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [[*ring, ring[0]]]},
        "properties": {"OCC_CLS": "Residential", "PROP_ADDR": recorded},
    }


class Service:
    """The footprint layer and the address points, scripted; ``down`` names a host that
    answers 503 (the client retries, then gives up) and ``bad`` one that answers an error."""

    def __init__(
        self,
        footprints: list[dict[str, Any]],
        points: list[dict[str, Any]],
        *,
        down: str | None = None,
        bad: str | None = None,
    ) -> None:
        self.footprints, self.points, self.down, self.bad = footprints, points, down, bad
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.asked.append(host)
        if host == self.down:
            return httpx.Response(503)
        if host == self.bad:
            return httpx.Response(200, json={"error": {"code": 400, "message": "bad"}})
        body = self.points if host == httpx.URL(pc.NAD_URL).host else self.footprints
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})


async def run_check(
    service: Service, address: str | None, pin: tuple[float, float], **kw: Any
) -> dict[str, Any]:
    """The check end to end on the mock services, with the product's settings unless given."""

    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(service)
    )
    options: dict[str, Any] = {
        "radius_m": pc.PIN_RADIUS_M,
        "margin_m": pc.PIN_MARGIN_M,
        "use_pin": pc.PIN_DECIDES,
    }
    options.update(kw)
    try:
        return await pc.check_pin(client, address, pin, **options)
    finally:
        await client.aclose()


FEATURES = [feature_of(HOUSE, "805 EXAMPLE DR"), feature_of(NEIGHBOUR, "807 EXAMPLE DR")]
POINTS = [nad("805", "Example Drive", 26, 1), nad("807", "Example Drive", -8, 1)]


async def test_end_to_end_a_street_pin_is_tied_to_the_house_by_its_address_point() -> None:
    got = await run_check(
        Service(FEATURES, POINTS), "805 Example Dr, Springfield, NC 00000", at(0, 0)
    )
    assert got["status"] == "moved" and got["by"] == "address_point"
    assert got["building"]["address_on_record"] is True
    assert got["building"]["area_m2"] == pytest.approx(144, rel=0.01)
    assert got["address_point"]["found"] and got["address_point"]["places"] == 1
    assert pc.inside(got["point"], HOUSE.ring) and got["searched"] == list(at(0, 0))
    assert [s["status"] for s in got["sources"]] == ["ok", "ok"]


async def test_end_to_end_the_address_points_down_falls_back_to_the_recorded_address() -> None:
    nad_host = httpx.URL(pc.NAD_URL).host
    got = await run_check(Service(FEATURES, POINTS, down=nad_host), "805 Example Dr", at(0, 0))
    assert got["status"] == "moved" and got["by"] == "recorded_address"
    assert got["address_point"] is None
    assert [(s["source"], s["status"]) for s in got["sources"]] == [
        ("us-usa-structures", "ok"),
        ("us-nad-address-points", "failed"),
    ]


@pytest.mark.parametrize("how", ["down", "bad"])
async def test_end_to_end_footprints_unreadable_is_unchecked(how: str) -> None:
    host = httpx.URL(pc.structures.URL).host
    service = Service(FEATURES, POINTS, **{how: host})  # type: ignore[arg-type]
    got = await run_check(service, "805 Example Dr", at(0, 0))
    assert got["status"] == "unchecked" and got["code"] == E.GEO_PIN_UNCHECKED
    assert got["point"] is None and got["sources"][0]["status"] == "failed"
    assert httpx.URL(pc.NAD_URL).host not in service.asked  # nothing more was asked


async def test_end_to_end_a_po_box_asks_no_address_point_and_says_why() -> None:
    service = Service(FEATURES, POINTS)
    got = await run_check(service, "PO Box 12, Springfield, NC", at(0, 0))
    assert httpx.URL(pc.NAD_URL).host not in service.asked
    # Nothing on record can name a building for a box: refused, and the reason says why.
    assert got["status"] == "refused" and "box" in got["why"] and got["point"] is None
    on_house = await run_check(service, "PO Box 12, Springfield, NC", at(25, 0))
    assert on_house["status"] == "refused" and on_house["code"] == E.GEO_PIN_NO_ADDRESS_POINT
    # The measured alternative (a 10 m snap by position) would take the pin's nearest building.
    snap = await run_check(
        service, "PO Box 12, Springfield, NC", at(0, 0), radius_m=10, margin_m=3, use_pin=True
    )
    assert snap["by"] == "pin" and "box" in snap["why"]


async def test_end_to_end_a_far_address_point_reads_the_footprints_round_it() -> None:
    far_house = keyed(300, 0, 12, "805 Example Dr")
    calls: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == httpx.URL(pc.NAD_URL).host:
            return httpx.Response(200, json={"features": [nad("805", "Example Dr", 306, 6)]})
        calls.append(request.url.params["geometry"])
        near_far = len(calls) > 1
        body = [feature_of(far_house, "805 EXAMPLE DR")] if near_far else FEATURES[1:]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": body})

    client = PoliteClient(host_interval_s=0, transport=httpx.MockTransport(answer))
    try:
        got = await pc.check_pin(client, "805 Example Dr", at(0, 0), radius_m=10, margin_m=3)
    finally:
        await client.aclose()
    assert len(calls) == 2 and got["status"] == "moved" and got["by"] == "address_point"
    assert got["moved_m"] == pytest.approx(306, abs=1)
    assert got["disagreement"] is None  # the pin was on no building


def test_footprints_read_twice_are_kept_once() -> None:
    house, shed = keyed(90, 0, 12, "805 Example Dr"), fp(110, 0, 8)
    assert pc.merge_footprints([house, shed], [shed, house], []) == [house, shed]


@pytest.mark.parametrize("point_east", [96.0, 140.0])
async def test_end_to_end_the_far_reads_overlap_and_the_house_is_still_one_building(
    point_east: float,
) -> None:
    """The first read (round the pin) and the second (round the far address point) both
    return the house. Listed twice, the house was its own runner-up "as near", so the address
    point's building was refused as ambiguous (and two copies of one record refused the
    recorded address): EVAL_REPORT 140.5. With the point 2 m off the house the address point
    ties it; with the point 20 m off, beyond its reach, the house's recorded address does."""
    house = keyed(90, -6, 12, "805 Example Dr")  # 90 to 102 m east
    neighbour = keyed(60, -6, 12, "807 Example Dr")

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == httpx.URL(pc.NAD_URL).host:
            body = {"features": [nad("805", "Example Dr", point_east, -8)]}
            return httpx.Response(200, json=body)
        features = [feature_of(house, "805 EXAMPLE DR"), feature_of(neighbour, "807 EXAMPLE DR")]
        return httpx.Response(200, json={"type": "FeatureCollection", "features": features})

    client = PoliteClient(host_interval_s=0, transport=httpx.MockTransport(answer))
    try:
        got = await pc.check_pin(
            client,
            "805 Example Dr",
            at(0, 0),
            radius_m=pc.PIN_RADIUS_M,
            margin_m=pc.PIN_MARGIN_M,
            use_pin=pc.PIN_DECIDES,
        )
    finally:
        await client.aclose()
    assert [s["source"] for s in got["sources"]].count(pc.structures.SOURCE) == 2
    assert got["status"] == "moved", got["why"]
    assert got["by"] == ("address_point" if point_east == 96.0 else "recorded_address")
    assert pc.inside(got["point"], house.ring)


def test_a_recorded_address_key_and_an_unreadable_one() -> None:
    assert pc.footprint_key("805 EXAMPLE DR") == KEY
    assert pc.footprint_key(None) is None and pc.footprint_key("") is None


def test_the_address_points_are_registered_with_their_terms() -> None:
    from basis.geo import registry

    entry = next(s for s in registry.load() if s.id == pc.NAD_SOURCE)
    assert entry.kind == "address-points" and entry.terms_class == "public-domain"
    assert pc.NAD_URL == entry.url + "/query"
    assert "without limitation" in entry.terms_quote and entry.credit
    # The gather never takes it for a parcel or imagery layer.
    assert entry not in registry.covering(registry.load(), 35.78, -78.78, "parcels")


# ------------------------------------------------------------------ edge cases as tests


def test_a_corner_lot_searched_onto_the_side_street_is_tied_back_to_its_building() -> None:
    """The address is on Example Drive; the search put it on the cross street, beside the
    neighbour across it. The address point on the house names the house."""
    corner = keyed(0, 0, 14, "805 Example Dr")
    across = keyed(24, 2, 12, "2 Oak St")
    side_street_pin = at(19, 7)  # on Oak Street, 5 m from the neighbour, 5 m from the house
    got = pc.decide(side_street_pin, [corner, across], KEY, point_at(7, 7), radius_m=10, margin_m=3)
    assert got.status == "moved" and got.footprint is corner and got.by == "address_point"
    blind = pc.decide(side_street_pin, [corner, across], None, None, radius_m=10, margin_m=3)
    assert blind.status == "refused" and blind.code == E.GEO_PIN_AMBIGUOUS  # never a guess


async def test_a_new_subdivision_the_records_do_not_have_is_refused_not_guessed() -> None:
    """No footprint yet and no address point: nothing ties the address to a building."""
    got = await run_check(Service([], []), "12 New Lane, Springfield, NC", at(0, 0))
    assert got["status"] == "refused" and got["code"] == E.GEO_PIN_OFF_BUILDING
    assert got["address_point"]["found"] is False and got["point"] is None


async def test_a_state_without_address_points_falls_back_to_the_footprints_own_address() -> None:
    got = await run_check(Service(FEATURES, []), "805 Example Dr", at(0, 0))
    assert got["by"] == "recorded_address" and got["address_point"]["found"] is False


async def test_a_rate_limited_address_point_service_is_recorded_and_the_check_goes_on() -> None:
    nad_host = httpx.URL(pc.NAD_URL).host

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == nad_host:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"type": "FeatureCollection", "features": FEATURES})

    async def no_wait(_s: float) -> None:
        return None

    client = PoliteClient(
        host_interval_s=0, retries=1, sleep=no_wait, transport=httpx.MockTransport(answer)
    )
    try:
        got = await pc.check_pin(client, "805 Example Dr", at(0, 0), radius_m=10, margin_m=3)
    finally:
        await client.aclose()
    assert got["by"] == "recorded_address"
    nad = next(s for s in got["sources"] if s["source"] == pc.NAD_SOURCE)
    assert nad["status"] == "failed" and nad["code"]


async def test_two_sources_that_disagree_by_more_than_the_building_are_both_kept() -> None:
    """The search put the pin on the neighbour; the address point is on the house 26 m away:
    the address point wins and the disagreement is recorded for the page."""
    got = await run_check(Service(FEATURES, POINTS), "805 Example Dr", at(-8, 1))
    assert (
        got["status"] == "moved"
        and got["disagreement"] == "the search's pin is on another building"
    )
    assert got["moved_m"] > 12  # more than the building's own size
