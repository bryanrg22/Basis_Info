"""The harness that takes more typed addresses through the product's search and placement
check (``evals.typed_address_more``, EVAL_REPORT 196): which houses are chosen and that the
choice stays frozen, when one more page load may be made, when a capture stops the run, what
becomes a case, and how the live check is held against the replayed one."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from basis.capture.signals import BLOCK_CODES
from basis.errors.codes import E
from evals import pin_tiers_together as ptt
from evals import typed_address_more as ev
from evals import typed_address_runs as tar

NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
RING = [[-78.0, 35.0], [-77.9998, 35.0], [-77.9998, 35.0002], [-78.0, 35.0002]]


def ago(**kw: float) -> datetime:
    return NOW - timedelta(**kw)


def address(hid: str, line: str = "1 Example Rd, Springfield, NC 00000") -> dict[str, Any]:
    return {"id": hid, "kind": "private", "line": line, "truth": {"ring": RING, "state": "NC"}}


# ------------------------------------------------------------------ which houses


def test_the_choice_is_the_draws_order_less_what_was_typed_or_searched() -> None:
    order = ["h1", "h2", "h3", "h4", "h5", "h6", "h7"]
    assert ev.choose(order, ["h1", "h2"], ["h4"], 3) == ["h3", "h5", "h6"]


def test_the_choice_never_reorders_and_never_repeats_a_house() -> None:
    assert ev.choose(["h9", "h3", "h9", "h5"], [], [], 5) == ["h9", "h3", "h5"]


def test_fewer_houses_left_than_asked_gives_what_there_is() -> None:
    assert ev.choose(["h1", "h2"], ["h1"], [], 5) == ["h2"]
    assert ev.choose(["h1"], ["h1"], [], 5) == []


def test_the_frozen_choice_holds_only_for_the_same_ids_order_and_lines() -> None:
    rows = [address("h1", "1 A St, X, NC"), address("h2", "2 B St, X, NC")]
    frozen = ev.frozen_doc(rows, sha="abc", at="2026-12-18T00:00:00+00:00")
    assert frozen["ids"] == ["h1", "h2"]
    assert frozen["commit"] == "abc"
    assert frozen["caps"]["loads_per_hour"] == ev.LOADS_PER_HOUR == 5
    assert frozen["caps"]["loads_per_day"] == ev.LOADS_PER_DAY == 30
    assert ev.still_frozen(rows, frozen)
    assert not ev.still_frozen(rows[::-1], frozen)
    assert not ev.still_frozen(rows[:1], frozen)
    assert not ev.still_frozen([rows[0], address("h3", "2 B St, X, NC")], frozen)
    # The same houses with another line typed are not what was frozen.
    assert not ev.still_frozen([rows[0], address("h2", "2 B Street, X, NC")], frozen)


def test_freezing_twice_is_refused(tmp_path: Any) -> None:
    ev._write(tmp_path / "addresses.json", [address("h1")])
    args = ev.parser().parse_args(["freeze", "--out", str(tmp_path)])
    assert ev.run_freeze(args) == 0
    with pytest.raises(SystemExit):
        ev.run_freeze(args)


# ------------------------------------------------------------------ the caps


def test_a_first_load_may_be_made_at_once() -> None:
    assert ev.may_load([], NOW) is None


def test_the_fifth_load_of_an_hour_is_the_last() -> None:
    four = [ago(minutes=m) for m in (55, 45, 35, 25)]
    assert ev.may_load(four, NOW) is None
    five = [*four, ago(minutes=15)]
    # The next one waits until the oldest of the five is an hour old.
    assert ev.may_load(five, NOW) == five[0] + timedelta(hours=1)


def test_a_load_exactly_an_hour_old_has_aged_out() -> None:
    five = [ago(minutes=m) for m in (60, 50, 40, 30, 20)]
    assert ev.may_load(five, NOW) is None


def test_the_day_cap_counts_every_ledger_together() -> None:
    # 29 loads between 23 and 2 hours ago, none in the last hour: one more fits, no further.
    old = [ago(hours=2) - timedelta(minutes=40 * i) for i in range(29)]
    assert ev.may_load(old, NOW) is None
    thirty = [*old, ago(hours=1, minutes=30)]
    assert ev.may_load(thirty, NOW) == min(thirty) + timedelta(days=1)
    # Loads older than a day do not count.
    assert ev.may_load([*old, ago(hours=30)], NOW) is None


def test_the_order_of_the_loads_does_not_matter() -> None:
    five = [ago(minutes=m) for m in (15, 55, 35, 45, 25)]
    assert ev.may_load(five, NOW) == ago(minutes=55) + timedelta(hours=1)


def test_two_loads_are_kept_twelve_minutes_apart() -> None:
    assert ev.GAP_S == 720.0
    assert ev.may_load([ago(minutes=5)], NOW) == ago(minutes=5) + timedelta(seconds=ev.GAP_S)
    assert ev.may_load([ago(minutes=12)], NOW) is None
    assert ev.may_load([ago(minutes=5)], NOW, gap_s=0.0) is None


def test_the_longest_wait_wins() -> None:
    five = [ago(minutes=m) for m in (30, 25, 20, 15, 1)]
    assert ev.may_load(five, NOW) == five[0] + timedelta(hours=1)


# ------------------------------------------------------------------ a block stops the run


@pytest.mark.parametrize("code", sorted(BLOCK_CODES | {E.CAPTURE_BREAKER_OPEN}))
def test_a_block_signal_or_the_open_breaker_is_a_block(code: str) -> None:
    assert ev.blocked({"status": "waiting", "code": code}) == code
    assert ev.blocked({"status": "failed", "code": code}) == code


def test_a_spent_cap_an_ordinary_failure_and_no_code_are_not_a_block() -> None:
    assert ev.blocked({"status": "waiting", "code": E.CAPTURE_CAPS_SPENT}) is None
    assert ev.blocked({"status": "failed", "code": E.CAPTURE_BLANK_RENDER}) is None
    assert ev.blocked({"status": "succeeded", "code": None}) is None


class FakeResponse:
    def __init__(self, doc: Any, status: int = 200) -> None:
        self._doc = doc
        self.status_code = status
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return self._doc

    def raise_for_status(self) -> None:
        assert self.status_code < 400


class FakeApi:
    """The API as the harness calls it: a study, the pin, one capture whose polls are scripted,
    and the property read. ``calls`` is every request made, in order."""

    def __init__(self, polls: list[dict[str, Any]], pin: dict[str, Any] | None = None) -> None:
        self.polls = polls
        self.pin = pin
        self.calls: list[tuple[str, str, Any]] = []

    async def call(self, method: str, path: str, body: Any = None, headers: Any = None) -> Any:
        self.calls.append((method, path, body))
        if method == "POST" and path == "/v1/studies":
            return FakeResponse({"id": "s1"})
        if method == "PUT" and path.endswith("/property/pin"):
            return FakeResponse({})
        if method == "POST" and path.endswith("/property/captures"):
            return FakeResponse({"id": "c1"}, 202)
        if method == "GET" and "/property/captures/" in path:
            return FakeResponse(self.polls.pop(0) if len(self.polls) > 1 else self.polls[0])
        if method == "GET" and path.endswith("/property"):
            return FakeResponse({"pin": self.pin})
        raise AssertionError((method, path))


PIN = {
    "address": "1 Example Rd",
    "lat": 35.0001,
    "lon": -77.9999,
    "placement_check": {
        "status": "moved",
        "by": "address_point",
        "code": None,
        "why": None,
        "searched": [-78.001, 35.0],
        "point": [-77.9999, 35.0001],
        "moved_m": 91.3,
        "applied": True,
        "building": {"outline": RING},
        "geocoder": None,
        "parcel": None,
        "dwelling": None,
    },
}


DONE: dict[str, Any] = {"status": "succeeded", "code": None, "views": [{}, {}], "notes": []}


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def pause(_s: float) -> None:
        return None

    monkeypatch.setattr(ev, "_pause", pause)


async def test_a_capture_is_asked_once_polled_to_its_end_and_its_pin_kept(no_sleep: None) -> None:
    api = FakeApi(
        [{"status": "queued", "code": None}, {"status": "running", "code": None}, DONE], PIN
    )
    state: dict[str, Any] = {}
    assert await ev.capture_one(api, address("h1"), state) is None
    assert state["done"] is True
    assert state["capture_status"] == "succeeded"
    assert state["views"] == 2
    assert state["live"]["searched"] == [-78.001, 35.0]
    assert state["live"]["outline"] == RING
    assert state["live"]["status"] == "moved"
    posts = [c for c in api.calls if c[0] == "POST" and c[1].endswith("/property/captures")]
    assert len(posts) == 1
    # Only the typed line is sent with the pin: no point.
    puts = [c for c in api.calls if c[0] == "PUT"]
    assert [c[2] for c in puts] == [{"address": address("h1")["line"]}]


async def test_the_pin_is_never_confirmed_and_no_gather_is_asked(no_sleep: None) -> None:
    api = FakeApi([DONE], PIN)
    await ev.capture_one(api, address("h1"), {})
    assert not any(c[2] and c[2].get("confirmed") for c in api.calls if c[0] == "PUT")
    assert not any(c[1].endswith("/property/public") for c in api.calls)


@pytest.mark.parametrize("status", ["waiting", "failed"])
async def test_a_block_signal_ends_the_capture_at_once_without_reading_the_pin(
    no_sleep: None, status: str
) -> None:
    blocked = {"status": status, "code": E.CAPTURE_RECAPTCHA, "message": "paused"}
    api = FakeApi([{"status": "running", "code": None}, blocked], PIN)
    state: dict[str, Any] = {}
    assert await ev.capture_one(api, address("h1"), state) == E.CAPTURE_RECAPTCHA
    assert state["blocked"] == E.CAPTURE_RECAPTCHA
    assert "done" not in state
    assert "live" not in state
    # Nothing was asked after the poll that showed the block.
    assert api.calls[-1][1].endswith("/property/captures/c1")
    assert sum("/property/captures/" in c[1] for c in api.calls) == 2


async def test_a_capture_waiting_on_a_spent_cap_is_waited_for(no_sleep: None) -> None:
    api = FakeApi([{"status": "waiting", "code": E.CAPTURE_CAPS_SPENT}, DONE], PIN)
    state: dict[str, Any] = {}
    assert await ev.capture_one(api, address("h1"), state) is None
    assert state["done"] is True


async def test_a_capture_that_never_ends_is_recorded_unfinished(
    no_sleep: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ev, "CAPTURE_BUDGET_S", -1.0)
    api = FakeApi([{"status": "running", "code": None}], PIN)
    state: dict[str, Any] = {}
    assert await ev.capture_one(api, address("h1"), state) is None
    assert state["unfinished"] is True
    assert "done" not in state


async def test_a_capture_already_asked_is_not_asked_again(no_sleep: None) -> None:
    api = FakeApi([DONE], PIN)
    state: dict[str, Any] = {"study_id": "s1", "capture_id": "c1"}
    await ev.capture_one(api, address("h1"), state)
    assert not any(c[0] == "POST" for c in api.calls)


def test_a_pin_with_no_check_keeps_nothing() -> None:
    assert ev.kept_live(None) is None
    assert ev.kept_live({"lat": 1.0, "placement_check": None}) is None
    refused = {"placement_check": {"status": "refused", "building": None, "searched": [1.0, 2.0]}}
    kept = ev.kept_live(refused)
    assert kept is not None
    assert kept["outline"] is None
    assert kept["searched"] == [1.0, 2.0]


# ------------------------------------------------------------------ cases


def test_a_captured_address_becomes_a_case_from_where_the_search_landed() -> None:
    rows = [address("h1"), address("h2"), address("h3"), address("h4")]
    runs: dict[str, dict[str, Any]] = {
        "h1": {"done": True, "live": {"searched": [-78.001, 35.0], "point": [-77.9, 35.1]}},
        "h2": {"done": True, "live": None},
        "h3": {"blocked": E.CAPTURE_WALL},
    }
    cases, left = ev.cases_of(rows, runs)
    assert [c["id"] for c in cases] == ["h1"]
    case = cases[0]
    # Its own set: section 174's 30 are "typed30" and are never mixed with these.
    assert case["set"] == ev.SET == "typed_more"
    # The first pin is the search's own point, not the pin after the check moved it.
    assert case["starts"] == {ev.START: [-78.001, 35.0]}
    assert case["truth"] == {"ring": RING, "point": None, "from_search": False}
    assert case["line"] == rows[0]["line"]
    assert left == {
        "h2": "the capture placed no point",
        "h3": "not captured",
        "h4": "not captured",
    }


def test_the_cases_are_read_by_section_195s_judge() -> None:
    cases, _ = ev.cases_of(
        [address("h1")], {"h1": {"done": True, "live": {"searched": [-78.001, 35.0]}}}
    )
    named = {
        "status": "moved",
        "by": "address_point",
        "code": None,
        "point": [-77.9999, 35.0001],
        "outline": RING,
    }
    got = ptt.judge(named, cases[0], cases[0]["starts"][ev.START], alone_refused=False)
    assert got["result"] == ptt.HOUSE
    other = {**named, "outline": [[p[0] + 0.01, p[1]] for p in RING]}
    got = ptt.judge(other, cases[0], cases[0]["starts"][ev.START], alone_refused=False)
    assert got["result"] == ptt.OTHER


def test_the_picture_is_drawn_from_the_search_point_and_the_pin_after_the_check() -> None:
    got = {
        "pin": {**PIN, "lat": 35.0001, "lon": -77.9999},
        "capture": {"status": "succeeded", "code": None, "notes": []},
    }
    assert ev.scored_for_picture(got) == {
        "searched": [-78.001, 35.0],
        "final": [-77.9999, 35.0001],
        "capture": {"status": "succeeded", "code": None},
    }
    assert ev.scored_for_picture({"pin": None, "capture": None}) == {
        "searched": None,
        "final": None,
        "capture": {"status": None, "code": None},
    }


# ------------------------------------------------------------------ live against replay


def replayed(hid: str, **check: Any) -> dict[str, Any]:
    base = {"status": "moved", "by": "address_point", "code": None, "point": [1.0, 2.0]}
    return {"id": hid, "shipped": {"check": {**base, "outline": RING, **check}}}


def test_the_live_check_and_the_replay_agree_member_for_member() -> None:
    live = {"status": "moved", "by": "address_point", "code": None, "point": [1.0, 2.0]}
    runs = {"h1": {"live": {**live, "outline": RING}}, "h2": {"live": {**live, "outline": RING}}}
    done = {"k1": replayed("h1"), "k2": replayed("h2")}
    assert ev.live_against_replay(runs, done) == {"compared": 2, "same": 2, "differ": []}


@pytest.mark.parametrize(
    ("member", "value"),
    [
        ("status", "on_building"),
        ("by", "parcel"),
        ("code", E.GEO_PIN_OFF_BUILDING),
        ("point", [1.0, 2.5]),
        ("outline", RING[::-1]),
    ],
)
def test_a_difference_in_any_member_of_the_decision_is_reported(member: str, value: Any) -> None:
    live = {"status": "moved", "by": "address_point", "code": None, "point": [1.0, 2.0]}
    runs = {"h1": {"live": {**live, "outline": RING}}}
    got = ev.live_against_replay(runs, {"k1": replayed("h1", **{member: value})})
    assert got["same"] == 0
    assert got["differ"] == [{"key": "k1", "id": "h1", "same": False, "differ": [member]}]


def test_a_house_with_no_live_check_differs_from_any_replay() -> None:
    got = ev.live_against_replay({}, {"k1": replayed("h1")})
    assert got["same"] == 0
    assert got["differ"][0]["differ"] == ["status", "by", "point", "outline"]


# ------------------------------------------------------------------ added to section 195


def test_two_count_rows_are_added_member_by_member() -> None:
    a = {"house": 2, "refused": 1, "checks": 3}
    b = {"house": 5, "another building": 4, "checks": 9}
    assert ev.added(a, b) == {"another building": 4, "checks": 12, "house": 7, "refused": 1}
    assert ev.added(b, a) == ev.added(a, b)
    assert ev.added({}, {}) == {}


def test_the_new_counts_are_added_to_section_195s_per_setup() -> None:
    new = {
        "alone": {"house": 15, "refused": 5, "checks": 20},
        "shipped": {"house": 17, "another building": 1, "refused": 2, "checks": 20},
    }
    before = {
        "typed30:earth": {
            "alone": {"house": 23, "refused": 7, "checks": 30},
            "shipped": {"house": 24, "refused": 6, "checks": 30},
        },
        "s140:earth": {
            "alone": {"house": 26, "another building": 1, "refused": 2, "checks": 29},
            "shipped": {"house": 27, "another building": 1, "refused": 1, "checks": 29},
        },
        "all": {
            "alone": {"house": 383, "another building": 27, "refused": 48, "checks": 458},
            "shipped": {"house": 394, "another building": 27, "refused": 37, "checks": 458},
        },
    }
    got = ev.combined(new, before)
    assert got["typed search"]["alone"] == {"checks": 50, "house": 38, "refused": 12}
    assert got["typed search"]["shipped"] == {
        "another building": 1,
        "checks": 50,
        "house": 41,
        "refused": 8,
    }
    assert got["every search pin"]["shipped"] == {
        "another building": 2,
        "checks": 79,
        "house": 68,
        "refused": 9,
    }
    assert got["all"]["shipped"] == {
        "another building": 28,
        "checks": 478,
        "house": 411,
        "refused": 39,
    }
    # The inputs are not changed by the adding.
    assert new["shipped"]["house"] == 17
    assert before["all"]["shipped"]["house"] == 394


async def test_the_capture_is_asked_by_section_174s_own_function(
    no_sleep: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One function asks the capture in both harnesses, so the method cannot drift apart.
    seen: list[str] = []

    async def start(api: Any, row: Any, state: dict[str, Any]) -> None:
        seen.append(row["id"])
        state.update(study_id="s1", capture_id="c1")

    monkeypatch.setattr(tar, "_start", start)
    api = FakeApi([DONE], PIN)
    await ev.capture_one(api, address("h1"), {})
    assert seen == ["h1"]
    assert not any(c[0] in ("POST", "PUT") for c in api.calls)
