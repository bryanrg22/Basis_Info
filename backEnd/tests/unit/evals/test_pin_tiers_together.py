"""The harness that runs the placement check's three further tiers together
(``evals.pin_tiers_together``, EVAL_REPORT 195): which tiers count as shipped, that the check
is handed them as the capture worker hands them, how a check is judged, how an order effect is
recognized, and the what-if for the dwelling rule after the geocoder's second look."""

from __future__ import annotations

import math
from typing import Any

import pytest

from basis.config import Settings
from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import pin_dwelling as pdw
from basis.geo import pin_geocode
from evals import pin_tiers_together as ev

K = 6_371_008.8 * math.pi / 180
LINE = "805 Example Dr, Springfield, NC 00000"
KEY = pc.address_key("805", "Example Dr")


def square(east_m: float, side_m: float, lat: float = 35.0) -> list[list[float]]:
    k = K * math.cos(math.radians(lat))
    x0 = -78.0 + east_m / k
    d_lon, d_lat = side_m / k, side_m / K
    return [[x0, lat], [x0 + d_lon, lat], [x0 + d_lon, lat + d_lat], [x0, lat + d_lat]]


HOUSE = square(0, 16)
GARAGE = square(30, 8)
CASE = {"truth": {"ring": HOUSE, "point": None}, "before_174": None}
START = [-78.0005, 35.0]


def check(status: str, outline: Any = None, by: str | None = None, **more: Any) -> dict[str, Any]:
    named = status in ("on_building", "moved")
    return {
        "status": status,
        "by": by if named else None,
        "code": None if named else E.GEO_PIN_OFF_BUILDING,
        "why": None,
        "point": [1.0, 2.0] if named else None,
        "moved_m": 5.0 if named else None,
        "outline": outline if named else None,
        "geocoder": None,
        "parcel": None,
        "dwelling": None,
        **more,
    }


def row(shipped: dict[str, Any], alone: dict[str, Any] | None = None, **single: Any) -> Any:
    refused = check("refused")
    out = {c: {"check": refused} for c in ev.CONFIGS}
    out["alone"] = {"check": alone or refused}
    for name, got in single.items():
        out[name] = {"check": got}
    out["shipped"] = {"check": shipped}
    return out


# ------------------------------------------------------------------ the shipped tiers


def test_the_shipped_tiers_are_the_three_the_settings_turn_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ev.shipped_tiers() == ("geocoder", "parcel", "dwelling")
    assert ev.tiers_of("shipped") == ev.shipped_tiers()
    # The class's own defaults, not this process's environment.
    monkeypatch.setenv("CAPTURE_PIN_PARCEL", "false")
    assert ev.shipped_tiers() == ("geocoder", "parcel", "dwelling")


def test_a_tier_whose_default_is_off_is_not_shipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Settings.model_fields["capture_pin_parcel"], "default", False)
    assert ev.shipped_tiers() == ("geocoder", "dwelling")


def test_each_configuration_names_its_tiers() -> None:
    assert ev.tiers_of("alone") == ()
    assert [ev.tiers_of(t) for t in ev.SINGLE] == [("geocoder",), ("parcel",), ("dwelling",)]
    assert ev.tiers_of("geocoder_parcel") == ("geocoder", "parcel")
    with pytest.raises(ValueError):
        ev.tiers_of("everything")


async def test_the_check_is_handed_the_tiers_as_the_capture_worker_hands_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from basis.capture import worker

    seen: list[dict[str, Any]] = []

    async def fake(*_a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw)
        return {"status": "refused"}

    monkeypatch.setattr(pc, "check_pin", fake)
    checker, client = worker.pin_checker(Settings(_env_file=None))
    assert checker is not None and client is not None
    await checker(LINE, 35.0, -78.0)
    await client.aclose()
    theirs = seen[0]
    mine = ev.tier_kwargs(ev.shipped_tiers(), layers=theirs["parcels"], census=None)
    assert set(mine) == {"parcels", "geocoder", "dwelling"}
    for name in mine:
        assert (mine[name] is None) == (theirs[name] is None) is False, name
    assert mine["dwelling"] is theirs["dwelling"] is pdw.DEFAULT
    assert mine["parcels"] == theirs["parcels"]
    # And what the harness's own check passes beside them is the worker's.
    assert theirs["radius_m"] == pc.PIN_RADIUS_M and theirs["margin_m"] == pc.PIN_MARGIN_M
    assert theirs["use_pin"] == pc.PIN_DECIDES


def test_a_tier_that_is_off_is_handed_as_none() -> None:
    off = ev.tier_kwargs((), layers=["a layer"], census=None)
    assert off == {"parcels": None, "geocoder": None, "dwelling": None}
    one = ev.tier_kwargs(("parcel",), layers=["a layer"], census=None)
    assert one["parcels"] == ["a layer"] and one["geocoder"] is None and one["dwelling"] is None


# ------------------------------------------------------------------ judging


def test_a_check_is_judged_as_section_177_judged_it() -> None:
    def result(got: dict[str, Any]) -> dict[str, str]:
        return ev.judge(got, CASE, START, alone_refused=False)

    assert result(check("moved", HOUSE, "address_point")) == {"result": "house", "as_177": "house"}
    assert result(check("on_building", GARAGE, "pin"))["result"] == ev.OTHER
    assert result(check("refused"))["result"] == ev.REFUSED
    unchecked = {**check("refused"), "status": "unchecked"}
    assert result(unchecked)["result"] == ev.UNCHECKED


def test_where_the_check_alone_refused_the_overhead_label_is_the_truth() -> None:
    """Section 140 labelled an outbuilding at two houses; section 182's sheet names the house."""
    case = {"truth": {"ring": GARAGE, "point": None}, "before_174": None}
    named = check("moved", HOUSE, "dwelling")
    got = ev.judge(named, case, START, alone_refused=True, want=HOUSE, labelled=True)
    assert got == {"result": ev.HOUSE, "as_177": ev.OTHER}
    wrong = ev.judge(
        check("moved", GARAGE, "dwelling"),
        case,
        START,
        alone_refused=True,
        want=HOUSE,
        labelled=True,
    )
    assert wrong == {"result": ev.OTHER, "as_177": ev.HOUSE}


def test_a_building_named_at_a_complex_is_wrong_and_at_an_unsure_house_is_not_right() -> None:
    named = check("moved", HOUSE, "dwelling")
    complex_ = ev.judge(named, CASE, START, alone_refused=True, want="none", labelled=True)
    assert complex_["result"] == ev.OTHER
    unsure = ev.judge(named, CASE, START, alone_refused=True, want=None, labelled=True)
    assert unsure["result"] == ev.UNLABELLED and unsure["as_177"] == ev.HOUSE


def test_the_overhead_label_is_not_used_where_it_does_not_apply() -> None:
    named = check("moved", HOUSE, "address_point")
    # The check alone named a building: section 177's judgment stands whatever the sheet says.
    assert ev.judge(named, CASE, START, alone_refused=False, want="none", labelled=True) == {
        "result": ev.HOUSE,
        "as_177": ev.HOUSE,
    }
    # No sheet for the house: section 177's truth.
    assert ev.judge(named, CASE, START, alone_refused=True)["result"] == ev.HOUSE
    # A refusal is never wrong, labelled or not.
    refused = ev.judge(
        check("refused"), CASE, START, alone_refused=True, want="none", labelled=True
    )
    assert refused["result"] == ev.REFUSED


# ------------------------------------------------------------------ order effects


def test_a_check_that_names_a_building_alone_predicts_itself() -> None:
    named = check("on_building", HOUSE, "address_point")
    got = ev.order_effect(row(named, alone=named))
    assert got == {
        "named": [],
        "conflict": False,
        "predicted": "alone",
        "holds": True,
        "only_together": False,
    }
    moved = {**named, "point": [9.0, 9.0]}
    assert not ev.order_effect(row(moved, alone=named))["holds"]


def test_the_one_tier_that_names_a_building_predicts_the_shipped_check() -> None:
    by_parcel = check("moved", HOUSE, "parcel")
    got = ev.order_effect(row(by_parcel, parcel=by_parcel))
    assert got["named"] == ["parcel"] and got["predicted"] == "parcel" and got["holds"]
    elsewhere = ev.order_effect(row(check("moved", GARAGE, "address_point"), parcel=by_parcel))
    assert elsewhere["predicted"] == "parcel" and not elsewhere["holds"]
    refused = ev.order_effect(row(check("refused"), parcel=by_parcel))
    assert not refused["holds"]


def test_two_tiers_naming_different_buildings_is_a_conflict() -> None:
    a, b = check("moved", HOUSE, "parcel"), check("moved", GARAGE, "dwelling")
    got = ev.order_effect(row(a, parcel=a, dwelling=b))
    assert got["named"] == ["parcel", "dwelling"]
    assert got["conflict"] and got["predicted"] is None and not got["holds"]
    same_building = ev.order_effect(row(a, parcel=a, geocoder={**a, "by": "address_point"}))
    assert not same_building["conflict"] and same_building["predicted"] == "geocoder"


def test_no_tier_naming_a_building_predicts_a_refusal() -> None:
    assert ev.order_effect(row(check("refused")))["holds"]
    # Its code may be a tier's own: still a refusal.
    other_code = {**check("refused"), "code": E.GEO_PIN_AMBIGUOUS}
    assert ev.order_effect(row(other_code))["holds"]
    together = ev.order_effect(row(check("moved", HOUSE, "parcel")))
    assert together["only_together"] and not together["holds"]


# ------------------------------------------------------------------ the spy and the what-if


async def test_the_spy_hands_the_second_look_on_unchanged_and_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    look = pin_geocode.SecondLook({"asked": True}, ())

    async def second_look(*_a: Any, **_kw: Any) -> Any:
        return look

    monkeypatch.setattr(pin_geocode, "second_look", second_look)
    got: list[Any] = []

    async def fake_check(*_a: Any, **kw: Any) -> dict[str, Any]:
        if kw["geocoder"] is not None:
            asked: Any = pin_geocode.second_look  # whatever the harness put in its place
            got.append(await asked())
        return {"status": "refused"}

    monkeypatch.setattr(pc, "check_pin", fake_check)
    answer, seen = await ev._spy_check(
        None, LINE, START, {"geocoder": object(), "parcels": None, "dwelling": None}
    )
    assert answer == {"status": "refused"} and seen is look and got == [look]
    assert pin_geocode.second_look is second_look
    _, none = await ev._spy_check(
        None, LINE, START, {"geocoder": None, "parcels": None, "dwelling": None}
    )
    assert none is None

    async def failing(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("down")

    monkeypatch.setattr(pc, "check_pin", failing)
    with pytest.raises(RuntimeError):
        await ev._spy_check(None, LINE, START, {"geocoder": None})
    assert pin_geocode.second_look is second_look


def footprint(ring: list[list[float]], side_m: float, key: str | None = KEY) -> pc.Footprint:
    return pc.Footprint(tuple((x, y) for x, y in ring), side_m * side_m, key)


async def test_the_what_if_asks_the_dwelling_rule_on_the_second_looks_buildings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    house, garage = footprint(HOUSE, 16), footprint(GARAGE, 8)

    async def none_more(*_a: Any, **_kw: Any) -> list[pc.Footprint]:
        return []

    monkeypatch.setattr(pc, "footprints_near", none_more)
    look = pin_geocode.SecondLook({"asked": True}, (house, garage))
    got = await ev.dwelling_after(None, LINE, look)
    assert got is not None and got["carrying"] == 2
    assert got["record"]["tied"] is True and got["record"]["ratio"] == 4.0
    assert got["outline"] == [[round(x, 7), round(y, 7)] for x, y in HOUSE]
    # Two homes of like size: the rule refuses, and the what-if names nothing.
    twin = footprint(square(30, 14), 14)
    close = await ev.dwelling_after(None, LINE, pin_geocode.SecondLook({}, (house, twin)))
    assert close is not None and close["outline"] is None
    assert close["record"]["code"] == E.GEO_PIN_DWELLING_CLOSE


async def test_the_what_if_does_not_arise_without_two_carrying_buildings() -> None:
    house, other = footprint(HOUSE, 16), footprint(GARAGE, 8, "807|EXAMPLE DR")
    assert await ev.dwelling_after(None, LINE, None) is None
    one = pin_geocode.SecondLook({}, (house, other))
    assert await ev.dwelling_after(None, LINE, one) is None
    # The look itself decided (tied, or refused because two places disagree): nothing to ask.
    decided = pc.Decision("moved", "address_point", house, (0.0, 0.0), 1.0)
    two = (house, footprint(GARAGE, 8))
    assert await ev.dwelling_after(None, LINE, pin_geocode.SecondLook({}, two, decided)) is None
    assert await ev.dwelling_after(None, "PO Box 4, Springfield, NC", one) is None


# ------------------------------------------------------------------ the summary


def judged(got: dict[str, Any], result: str, as_177: str | None = None) -> dict[str, Any]:
    return {"check": got, "judged": {"result": result, "as_177": as_177 or result}}


def done_of() -> dict[str, Any]:
    refused = check("refused")
    named = check("on_building", HOUSE, "address_point")
    by_dwelling = check("moved", HOUSE, "dwelling", dwelling={"tied": True})
    asked_parcel = {**refused, "parcel": {"tied": False}}
    rows: dict[str, Any] = {
        "s140:h1:census": {
            "set": "s140",
            "id": "h1",
            "start": "census",
            **{c: judged(named, ev.HOUSE) for c in ev.CONFIGS},
        },
        "s140:h2:census": {
            "set": "s140",
            "id": "h2",
            "start": "census",
            **{c: judged(refused, ev.REFUSED) for c in ev.CONFIGS},
            "dwelling": judged(by_dwelling, ev.HOUSE, ev.OTHER),
            "shipped": judged(by_dwelling, ev.HOUSE, ev.OTHER),
        },
        "typed30:h3:earth": {
            "set": "typed30",
            "id": "h3",
            "start": "earth",
            **{c: judged(refused, ev.REFUSED) for c in ev.CONFIGS},
            "parcel": judged(asked_parcel, ev.REFUSED),
        },
    }
    for r in rows.values():
        r["order"] = ev.order_effect(r)
        r["dwelling_after_geocoder"] = None
    rows["typed30:h3:earth"]["dwelling_after_geocoder"] = {
        "carrying": 2,
        "record": {"ratio": 1.9, "tied": False},
        "judged": ev.REFUSED,
    }
    return rows


def test_the_summary_counts_each_group_and_configuration() -> None:
    doc = ev.summarize(done_of())
    assert doc["shipped_tiers"] == ["geocoder", "parcel", "dwelling"]
    assert doc["table"]["all"]["alone"] == {"house": 1, "refused": 2, "checks": 3}
    assert doc["table"]["all"]["shipped"] == {"house": 2, "refused": 1, "checks": 3}
    assert doc["table"]["refused alone"]["shipped"] == {"house": 1, "refused": 1, "checks": 2}
    assert doc["table"]["typed30:earth"]["shipped"] == {"refused": 1, "checks": 1}
    assert doc["refused_alone_as_177_judged"]["shipped"] == {ev.OTHER: 1, "refused": 1}
    assert [c["key"] for c in doc["changed"]] == ["s140:h2:census"]
    assert doc["changed"][0]["single_tiers_naming"] == ["dwelling"]
    # The change is counted by the frozen judgment; section 177's is kept beside it.
    assert doc["changed"][0]["before"] == ev.REFUSED and doc["changed"][0]["after"] == ev.HOUSE
    assert doc["changed"][0]["as_177"] == ev.OTHER
    assert doc["regression"] == {"checks": 1, "identical": 1, "tier_asked": 0}
    assert doc["order"]["holds"] == 3 and doc["order"]["not_as_predicted"] == []
    assert doc["order"]["asked_alone_not_shipped"]["parcel"] == ["typed30:h3:earth"]
    assert doc["tiers_on_refused"]["dwelling"] == {"asked": 1, "tied": 1}
    assert doc["still_refused"]["checks"] == 1 and doc["still_refused"]["houses"] == 1
    assert doc["dwelling_after_geocoder"] == [
        {"key": "typed30:h3:earth", "carrying": 2, "ratio": 1.9, "tied": False, "judged": "refused"}
    ]


def test_a_tier_asked_on_a_check_that_named_a_building_shows_in_the_regression() -> None:
    done = done_of()
    named = done["s140:h1:census"]
    named["shipped"] = judged({**named["alone"]["check"], "geocoder": {"asked": True}}, ev.HOUSE)
    assert ev.summarize(done)["regression"] == {"checks": 1, "identical": 1, "tier_asked": 1}
    named["shipped"] = judged(check("moved", GARAGE, "parcel"), ev.OTHER)
    assert ev.summarize(done)["regression"]["identical"] == 0
    # The same status on another point or outline is not the same decision.
    for member, value in (("point", [9.0, 9.0]), ("outline", GARAGE), ("by", "pin")):
        named["shipped"] = judged({**named["alone"]["check"], member: value}, ev.HOUSE)
        assert ev.summarize(done)["regression"]["identical"] == 0, member


def test_drift_compares_todays_decisions_with_the_recorded_ones() -> None:
    done = done_of()
    recorded = {
        k: {
            "alone": {"check": r["alone"]["check"]},
            "both": {"check": r["geocoder_parcel"]["check"]},
        }
        for k, r in done.items()
    }
    recorded["s140:h1:census"]["alone"] = {"check": check("refused")}
    recorded["typed30:h3:earth"]["geocoder"] = {"error": "no check kept"}
    on = done["s140:h2:census"]["shipped"]["check"]
    product = {
        "refused": {"s140:h2:census": {"on": done["s140:h2:census"]["dwelling"]["check"]}},
        "regression": {
            "s140:h2:census": {"both": {"on": {k: on[k] for k in ("status", "by", "code")}}},
            "s140:h1:census": {"both": {"on": {"status": "refused", "by": None, "code": "x"}}},
        },
    }
    got = ev.drift(done, recorded, product)
    assert got["177:alone"] == {"compared": 3, "same": 2, "differ": ["s140:h1:census"]}
    assert got["177:both"]["same"] == 3
    assert got["177:geocoder"]["compared"] == 0
    assert got["182:dwelling"] == {"compared": 1, "same": 1, "differ": []}
    assert got["182:all three"] == {"compared": 2, "same": 1, "differ": ["s140:h1:census"]}


def test_two_runs_are_compared_member_for_member() -> None:
    a = done_of()
    b = done_of()
    assert ev.differing(a, b) == []
    b["s140:h2:census"]["shipped"]["check"]["point"] = [0.0, 0.0]
    del b["typed30:h3:earth"]
    assert ev.differing(a, b) == ["s140:h2:census", "typed30:h3:earth"]
