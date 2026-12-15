"""``CAPTURE_PIN_CHECK`` in the capture (EVAL_REPORT 140): what the placement check does to the
point a search places.

* ``off`` (or no checker): the pin is exactly where the search put it and carries no check:
  the path before section 140, unchanged.
* ``record``: the pin stays where the search put it; the check is stored beside it, ``applied``
  false even when the check found another building.
* ``move``: a check that tied the address to a building the search's point is not on puts the
  pin on that building and centres every view there; a refused, unchecked or on-building check
  leaves the search's point.
* A checker that raises never stops the capture: the pin is placed unchecked and one log line
  carries ``BASIS-GEO-031``.
* An engineer's point is never checked (the checker is not even called).
* The setting's default is ``move`` (section 140.5) and reaches the runner's options.
"""

from __future__ import annotations

import logging
import random
import uuid
from collections.abc import Mapping
from typing import Any

import pytest
from capturetest_support import Clock, FakeBrowser, MemoryStorage, factory

from basis.capture.governor import GovernorConfig
from basis.capture.runner import CaptureOptions, CaptureRunner, Done
from basis.capture.store import MemoryCaptureStore, PinRow
from basis.config import Settings
from basis.errors.codes import E

BUCKET = "bucket"
STUDY = uuid.UUID("00000000-0000-4000-8000-000000000001")
CONFIG = GovernorConfig()


def address_pin() -> PinRow:
    return PinRow(
        study_id=STUDY,
        address="1 Main St, Anytown, IA",
        lat=None,
        lon=None,
        source="engineer",
        version=1,
    )


def point_pin() -> PinRow:
    return PinRow(
        study_id=STUDY,
        address=None,
        lat=41.60,
        lon=-93.60,
        source="engineer",
        version=3,
        confirmed=True,
    )


SEARCHED = (41.600000, -93.600000)  # where the scripted search lands (lat, lon)
BUILDING = [-93.60021, 41.60008]  # a point on the building the address names (lon, lat)


def moved_check() -> dict[str, Any]:
    return {
        "status": "moved",
        "by": "address_point",
        "searched": [SEARCHED[1], SEARCHED[0]],
        "point": BUILDING,
        "moved_m": 19.6,
        "building": {"outline": [], "area_m2": 180.0, "address_on_record": True},
        "address_point": None,
        "why": None,
        "code": None,
        "disagreement": None,
        "sources": [],
    }


class Checker:
    def __init__(self, answer: Mapping[str, Any] | Exception) -> None:
        self.answer = answer
        self.calls: list[tuple[str | None, float, float]] = []

    async def __call__(self, address: str | None, lat: float, lon: float) -> Mapping[str, Any]:
        self.calls.append((address, lat, lon))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


async def capture(
    mode: str, checker: Checker | None, pin: PinRow | None = None
) -> tuple[MemoryCaptureStore, FakeBrowser]:
    store = MemoryCaptureStore()
    browser = FakeBrowser()
    clock = Clock()
    row = store.add_capture(STUDY, pin or address_pin())
    runner = CaptureRunner(
        store,
        MemoryStorage(),  # type: ignore[arg-type]
        BUCKET,
        factory(browser),  # type: ignore[arg-type]
        config=CONFIG,
        holder="w1",
        settle_s=0,
        clock=clock,
        sleep=clock.sleep,
        rng=random.Random(7),
        options=CaptureOptions(pin_check=mode),
        pin_checker=checker,
    )
    assert await runner.run(row.id) == Done(6)
    return store, browser


@pytest.mark.parametrize(("mode", "with_checker"), [("off", True), ("move", False)])
async def test_off_or_without_a_checker_the_search_point_stands_unchecked(
    mode: str, with_checker: bool
) -> None:
    checker = Checker(moved_check()) if with_checker else None
    store, _ = await capture(mode, checker)
    pin = store.pins[STUDY]
    assert (pin.lat, pin.lon, pin.source, pin.version) == (*SEARCHED, "search", 2)
    assert store.placement_checks[STUDY] is None
    assert checker is None or checker.calls == []
    assert {v.lat for v in store.views} == {SEARCHED[0]}


async def test_record_keeps_the_search_point_and_stores_the_check() -> None:
    checker = Checker(moved_check())
    store, _ = await capture("record", checker)
    assert checker.calls == [("1 Main St, Anytown, IA", *SEARCHED)]
    pin = store.pins[STUDY]
    assert (pin.lat, pin.lon) == SEARCHED
    check = store.placement_checks[STUDY]
    assert check is not None
    assert check["status"] == "moved" and check["mode"] == "record" and check["applied"] is False
    assert {v.lat for v in store.views} == {SEARCHED[0]}


async def test_move_puts_the_pin_and_every_view_on_the_building() -> None:
    store, browser = await capture("move", Checker(moved_check()))
    pin = store.pins[STUDY]
    assert (pin.lon, pin.lat, pin.source, pin.confirmed) == (*BUILDING, "search", False)
    check = store.placement_checks[STUDY]
    assert check is not None and check["applied"] is True and check["mode"] == "move"
    assert {(v.lon, v.lat) for v in store.views} == {tuple(BUILDING)}
    assert len(browser.loads) == 1  # the check costs no page load


@pytest.mark.parametrize(
    "status", [("refused", E.GEO_PIN_AMBIGUOUS), ("unchecked", E.GEO_PIN_UNCHECKED)]
)
async def test_move_leaves_a_refused_or_unchecked_pin_where_the_search_put_it(
    status: tuple[str, str],
) -> None:
    answer = {**moved_check(), "status": status[0], "point": None, "code": status[1]}
    store, _ = await capture("move", Checker(answer))
    pin = store.pins[STUDY]
    assert (pin.lat, pin.lon) == SEARCHED
    check = store.placement_checks[STUDY]
    assert check is not None and check["applied"] is False and check["code"] == status[1]


async def test_on_building_is_not_moved_even_with_a_point() -> None:
    answer = {**moved_check(), "status": "on_building", "point": [SEARCHED[1], SEARCHED[0]]}
    store, _ = await capture("move", Checker(answer))
    assert (store.pins[STUDY].lat, store.pins[STUDY].lon) == SEARCHED
    assert store.placement_checks[STUDY]["applied"] is False  # type: ignore[index]


async def test_a_checker_that_fails_never_stops_the_capture(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="basis.capture.runner"):
        store, _ = await capture("move", Checker(RuntimeError("network down")))
    assert (store.pins[STUDY].lat, store.pins[STUDY].lon) == SEARCHED
    assert store.placement_checks[STUDY] is None
    lines = [r for r in caplog.records if getattr(r, "error_code", None) == E.GEO_PIN_UNCHECKED]
    assert len(lines) == 1


async def test_an_engineers_point_is_never_checked() -> None:
    checker = Checker(moved_check())
    store, _ = await capture("move", checker, pin=point_pin())
    assert checker.calls == []
    assert store.pins[STUDY] == point_pin()
    assert STUDY not in store.placement_checks


def test_the_default_moves_the_pin_and_reaches_the_runner() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.capture_pin_check == "move"
    assert CaptureOptions.of(settings).pin_check == "move"
    off = Settings(_env_file=None, capture_pin_check="off")  # type: ignore[call-arg]
    assert CaptureOptions.of(off).pin_check == "off"
