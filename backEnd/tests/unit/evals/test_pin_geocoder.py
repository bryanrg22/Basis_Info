"""The geocoder-tier harness (``evals.pin_geocoder``, EVAL_REPORT 177): how a check is judged
against the house, how a recorded geocoder answer is replayed, what the summary counts as a
regression and as a changed outcome; and the typed-address run's refused pins (``evals.
typed_address_runs``): recorded as refused, not confirmed and gathered (section 177)."""

from __future__ import annotations

import math
from typing import Any

import pytest

from basis.geo import pin_geocode as pg
from basis.geo.http import SourceError
from evals import pin_geocoder as h
from evals import typed_address_runs as tar

LON, LAT = -94.42, 39.09
K_LAT = 6_371_008.8 * math.pi / 180


def at(east_m: float, north_m: float) -> list[float]:
    k = K_LAT * math.cos(math.radians(LAT))
    return [LON + east_m / k, LAT + north_m / K_LAT]


def square(east_m: float, north_m: float, side_m: float) -> list[list[float]]:
    return [
        at(east_m, north_m),
        at(east_m + side_m, north_m),
        at(east_m + side_m, north_m + side_m),
        at(east_m, north_m + side_m),
    ]


HOUSE = square(0, 0, 12)
SHED = square(30, 0, 6)


def check(status: str, outline: Any = None, point: Any = None, code: Any = None) -> dict:
    return {
        "status": status,
        "by": None if outline is None else "address_point",
        "code": code,
        "point": point,
        "building": None if outline is None else {"outline": outline},
    }


def test_a_check_is_judged_against_the_house_footprint() -> None:
    truth = {"ring": HOUSE, "point": None}
    named = h.judge(check("moved", HOUSE, at(6, 6)), truth, at(-50, 0))
    assert named["result"] == h.HOUSE and named["to_house_m"] == 0.0
    other = h.judge(check("moved", SHED, at(33, 3)), truth, at(-50, 0))
    assert other["result"] == h.OTHER and other["to_house_m"] == pytest.approx(21, abs=0.5)


def test_a_refusal_is_judged_where_the_pin_stays() -> None:
    truth = {"ring": HOUSE, "point": None}
    got = h.judge(check("refused", code="BASIS-GEO-030"), truth, at(-50, 6))
    assert got["result"] == h.REFUSED and got["to_house_m"] == pytest.approx(50, abs=0.5)
    assert h.judge(check("unchecked"), truth, at(3, 3))["result"] == h.UNCHECKED


def test_a_habs_house_is_judged_by_its_measured_point() -> None:
    truth = {"ring": None, "point": at(6, 6)}
    assert h.judge(check("on_building", HOUSE, at(6, 6)), truth, at(6, 6))["result"] == h.HOUSE
    assert h.judge(check("moved", SHED, at(33, 3)), truth, at(0, 0))["result"] == h.OTHER


async def test_a_recorded_answer_is_replayed_as_the_geocoder_gave_it() -> None:
    got = await h.recorded_geocoder({"point": at(1, 2), "state": "MO", "zip": "64050"})("x")
    assert got.point == pytest.approx(tuple(at(1, 2))) and got.state == "MO"
    nominatim = await h.recorded_geocoder({"match": True, "lonlat": at(3, 4), "display": "d"})("x")
    assert nominatim.point == pytest.approx(tuple(at(3, 4))) and nominatim.matched == "d"
    none = await h.recorded_geocoder({"point": None, "why": "no range"})("x")
    assert none.point is None and none.why == "no range"
    assert (await h.recorded_geocoder({"match": False})("x")).point is None
    for failed in (None, {"failed": "BASIS-GEO-006"}):
        with pytest.raises(SourceError):
            await h.recorded_geocoder(failed)("x")


def test_two_checks_decide_the_same_only_when_every_decision_member_is_equal() -> None:
    a = {"status": "moved", "by": "address_point", "code": None, "point": [1, 2], "outline": [1]}
    assert h.same_decision(a, {**a, "sources": ["other timings"], "geocoder": None})
    for k, v in (("status", "on_building"), ("by", "parcel"), ("point", [1, 3]), ("outline", [2])):
        assert not h.same_decision(a, {**a, k: v})


def _row(set_: str, hid: str, alone: str, code: Any, **tiers: Any) -> dict[str, Any]:
    def entry(result: str, by: Any = None, geo: Any = None) -> dict[str, Any]:
        return {
            "check": {
                "status": "refused" if result == h.REFUSED else "moved",
                "by": by,
                "code": code if result == h.REFUSED else None,
                "point": None,
                "outline": None,
                "geocoder": geo,
            },
            "judged": {"result": result, "to_house_m": 1.0, "by": by},
            "seconds": 2.0,
        }

    row: dict[str, Any] = {"set": set_, "id": hid, "start": "earth", "alone": entry(alone)}
    for config, result in tiers.items():
        row[config] = entry(result, "address_point", {"tied": True, "to_search_m": 900.0})
    return row


def test_the_summary_counts_changes_and_the_regression() -> None:
    cases = [{"set": "typed30", "id": i, "state": "MO"} for i in ("a", "b", "c")]
    done = {
        "a": _row("typed30", "a", h.REFUSED, "BASIS-GEO-030", geocoder=h.HOUSE, both=h.HOUSE),
        "b": _row("typed30", "b", h.HOUSE, None),
        "c": _row("typed30", "c", h.REFUSED, "BASIS-GEO-029"),
    }
    # The regression runs: both tiers on, deciding as alone (b), and one that changed (c).
    done["b"]["both"] = done["b"]["alone"]
    done["c"]["both"] = {
        **done["c"]["alone"],
        "check": {**done["c"]["alone"]["check"], "status": "moved"},
    }
    doc = h.summarize(cases, done)
    table = doc["groups"]["typed30:earth"]
    assert table["alone"]["results"] == {h.REFUSED: 2, h.HOUSE: 1}
    # A check the tiers were not asked on counts as it was alone.
    assert table["geocoder"]["results"] == {h.HOUSE: 2, h.REFUSED: 1}
    assert {(c["id"], c["config"]) for c in doc["changed"]} == {("a", "geocoder"), ("a", "both")}
    assert doc["regression"]["typed30:earth"] == {"checked": 2, "same": 1, "tier_asked": 0}


def test_a_refused_pin_is_left_for_the_engineer() -> None:
    assert tar.refused_pin({"placement_check": {"status": "refused"}})
    for status in ("on_building", "moved", "unchecked"):
        assert not tar.refused_pin({"placement_check": {"status": status}})
    assert not tar.refused_pin({"placement_check": None}) and not tar.refused_pin({})


class _Api:
    def __init__(self, pin: dict[str, Any]) -> None:
        self.pin = pin
        self.calls: list[tuple[str, str]] = []

    async def call(self, method: str, path: str, body: Any = None, headers: Any = None) -> Any:
        self.calls.append((method, path))

        class R:
            status_code = 200
            headers: dict[str, str] = {"ETag": '"1"'}

            def __init__(self, doc: dict[str, Any]) -> None:
                self._doc = doc

            def json(self) -> dict[str, Any]:
                return self._doc

            def raise_for_status(self) -> None:
                return None

        if path.endswith("/captures/c1"):
            return R({"status": "succeeded"})
        if path.endswith("/property"):
            return R({"pin": self.pin})
        return R({"id": "g1"})


@pytest.mark.parametrize("confirm", [False, True])
async def test_the_run_does_not_confirm_a_refused_pin_unless_asked(confirm: bool) -> None:
    pin = {"lat": LAT, "lon": LON, "address": "x", "placement_check": {"status": "refused"}}
    api = _Api(pin)
    state: dict[str, Any] = {"study_id": "s1", "capture_id": "c1"}
    done = await tar._advance(api, state, confirm_refused=confirm)  # type: ignore[arg-type]
    puts = [c for c in api.calls if c[0] == "PUT"]
    if confirm:
        assert not done and puts and "gather_id" in state
    else:
        assert done and not puts and state["refused"] is True
        assert state["gather"] is None and "engineer" in state["gather_why"]


def test_a_refused_pin_scores_as_refused_not_as_no_gather() -> None:
    row = {"id": "h1", "kind": "private", "truth": {"ring": HOUSE, "centre": at(6, 6)}}
    got = {"pin": {"lat": LAT, "lon": LON, "placement_check": {"status": "refused"}}}
    scored = tar.score_one(row, {}, got, None, None)
    assert scored["drafts"]["outcome"] == "refused_pin"


def test_the_tier_and_the_harness_agree_on_the_census_shape() -> None:
    # The harness keeps the product's parse of the answer; a replay gives it back unchanged.
    parsed = pg.parse_census(
        {
            "result": {
                "addressMatches": [
                    {
                        "coordinates": {"x": LON, "y": LAT},
                        "addressComponents": {"state": "MO", "zip": "64050"},
                        "matchedAddress": "1 A ST, X, MO, 64050",
                    }
                ]
            }
        }
    )
    assert parsed.point == (LON, LAT) and parsed.zip == "64050"


def test_section_174s_pictures_judge_a_decision_they_saw() -> None:
    before = {"status": "on_building", "by": "address_point", "code": None, "point": [1.0, 2.0]}
    case = {"before_174": {**before, "judged": {"final": "house"}}}
    rule_says_other = {"result": h.OTHER}
    assert h.pictured(before, rule_says_other, case) == h.HOUSE
    # Another decision than the one pictured keeps the rule's answer.
    moved = {**before, "point": [1.0, 2.5]}
    assert h.pictured(moved, rule_says_other, case) == h.OTHER
    # A refusal stays a refusal, and a case without pictures keeps the rule.
    assert h.pictured({**before, "status": "refused"}, {"result": h.REFUSED}, case) == h.REFUSED
    assert h.pictured(before, rule_says_other, {}) == h.OTHER
    elsewhere = {"before_174": {**before, "judged": {"final": "elsewhere"}}}
    assert h.pictured(before, {"result": h.HOUSE}, elsewhere) == h.OTHER
