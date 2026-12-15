"""The street capture's pure parts (``evals.street_capture``, EVAL_REPORT 145): the page-load
limits counted across ledgers, the panorama it opens and the second panorama it picks."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from evals import street_capture as sc


def _at(now: datetime, minutes: float) -> datetime:
    return now - timedelta(minutes=minutes)


def test_room_waits_for_the_hour_and_stops_for_a_full_day() -> None:
    now = datetime(2026, 12, 15, 12, tzinfo=UTC)
    assert sc.wait_for_room([], now) == timedelta(0)
    five = [_at(now, m) for m in (5, 10, 20, 30, 40)]
    assert sc.wait_for_room(five, now) == timedelta(0)
    six = [*five, _at(now, 50)]
    wait = sc.wait_for_room(six, now)
    assert wait is not None and timedelta(minutes=10) < wait <= timedelta(minutes=11)
    # 30 loads spread over the last 23 hours, none in the last hour: the day is full until the
    # oldest leaves, 59 minutes away, so the run waits rather than stops.
    day = [_at(now, 60 * 23 + 1)] + [_at(now, 90 + 40 * i) for i in range(29)]
    wait = sc.wait_for_room(day, now)
    assert wait is not None and wait <= timedelta(hours=1, minutes=1)
    # 30 loads in the last 2 hours: the day is full for 22 more hours: stop.
    assert sc.wait_for_room([_at(now, 61 + 2 * i) for i in range(30)], now) is None


def test_ledger_times_read_every_ledger(tmp_path: Path) -> None:
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(json.dumps({"at": "2026-12-15T11:00:00+00:00"}) + "\n\n")
    b.write_text(json.dumps({"at": "2026-12-15T11:30:00+00:00", "house": "x"}) + "\n")
    times = sc.ledger_times([a, b, tmp_path / "missing.jsonl"])
    assert len(times) == 2


def test_first_address_opens_the_chosen_panorama_turned_to_the_house() -> None:
    chosen = sc.House(
        "h", 39.0, -94.0, pano="ABCDEFGHIJKLMNOPQRSTUV", pano_lat=39.0002, pano_lon=-94.0
    )
    url = sc.first_address(chosen)
    assert "!1sABCDEFGHIJKLMNOPQRSTUV!2e0" in url and ",180.0h," in url
    assert "map_action=pano" in sc.first_address(sc.House("h", 39.0, -94.0))


def test_second_panorama_is_along_the_street_at_the_widest_crossing() -> None:
    house = sc.House("h", 39.0, -94.0)
    first = {"id": "P0", "lat": 39.0002, "lon": -94.0}  # 22 m north of the house
    near = {"id": "P1", "lat": 39.0002, "lon": -94.00003}  # 2.6 m: too close
    good = {"id": "P2", "lat": 39.0002, "lon": -94.00015}  # 13 m along the street
    better = {"id": "P3", "lat": 39.0002, "lon": -94.00025}  # 21.6 m
    far = {"id": "P4", "lat": 39.0002, "lon": -94.0005}  # 43 m: too far
    picked = sc.second_pano(first, [first, near, good, better, far], house)
    assert picked is not None and picked["id"] == "P3"
    assert sc.second_pano(first, [first, near, far], house) is None


def test_neighbours_read_from_the_metadata() -> None:
    place: list[object] = [None] * 6
    place[3] = [[[[2, "A"], None, [[None, None, 39.0, -94.0]]], ["broken"]]]
    raw = (")]}'\n" + json.dumps([[], [[None, None, None, None, None, [place]]]])).encode()
    assert sc.neighbours(raw) == [{"id": "A", "lat": 39.0, "lon": -94.0}]


class _Page:
    def __init__(self, url: str, html: str) -> None:
        self.url = url
        self._html = html

    async def content(self) -> str:
        return self._html

    async def screenshot(self) -> bytes:
        return b"png"


@pytest.mark.parametrize(
    ("url", "html", "statuses"),
    [
        ("https://www.google.com/sorry/index?continue=x", "<p>x</p>", []),
        ("https://www.google.com/maps/@1,2", "Our systems have detected unusual traffic", []),
        ("https://www.google.com/maps/@1,2", "<div>I'm not a robot</div>", []),
        ("https://www.google.com/maps/@1,2", "<p>ok</p>", [{"status": 200}, {"status": 429}]),
    ],
)
async def test_a_block_signal_stops_the_run_and_keeps_the_page(
    tmp_path: Path, url: str, html: str, statuses: list[dict[str, int]]
) -> None:
    with pytest.raises(sc.Blocked):
        await sc._check(_Page(url, html), statuses, tmp_path)
    assert (tmp_path / "blocked.png").read_bytes() == b"png"


async def test_an_ordinary_page_is_not_a_block(tmp_path: Path) -> None:
    await sc._check(
        _Page("https://www.google.com/maps/@1,2", "<p>street</p>"), [{"status": 200}], tmp_path
    )
    assert not (tmp_path / "blocked.png").exists()
