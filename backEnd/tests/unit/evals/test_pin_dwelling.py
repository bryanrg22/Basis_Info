"""The dwelling tier's harness (``evals.pin_dwelling``, EVAL_REPORT 182): how a check and a rule
are judged against the hand labels, and that the harness's rules and the product agree on
the candidates they see."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

from basis.geo import pin_dwelling as pdw
from evals import pin_dwelling as ev

K = 6_371_008.8 * math.pi / 180


def square(east_m: float, side_m: float, lat: float = 35.0) -> list[list[float]]:
    k = K * math.cos(math.radians(lat))
    x0 = -78.0 + east_m / k
    d_lon, d_lat = side_m / k, side_m / K
    return [[x0, lat], [x0 + d_lon, lat], [x0 + d_lon, lat + d_lat], [x0, lat + d_lat]]


HOUSE = square(0, 16)
GARAGE = square(30, 8)


def test_a_check_on_the_labelled_building_is_right_and_on_another_wrong() -> None:
    on = {"status": "moved", "outline": HOUSE}
    assert ev.judge_check(on, HOUSE) == ev.RIGHT
    assert ev.judge_check({"status": "moved", "outline": GARAGE}, HOUSE) == ev.WRONG


def test_naming_any_building_of_a_complex_is_wrong_and_a_refusal_never_is() -> None:
    assert ev.judge_check({"status": "on_building", "outline": HOUSE}, "none") == ev.WRONG
    for status in ("refused", "unchecked"):
        assert ev.judge_check({"status": status, "outline": None}, HOUSE) == ev.REFUSED
        assert ev.judge_check({"status": status, "outline": None}, "none") == ev.REFUSED


def test_an_ambiguous_house_is_left_out_of_the_score() -> None:
    assert ev.judge_check({"status": "moved", "outline": HOUSE}, None) == "unlabelled"


def test_a_rule_refusing_is_refused_and_naming_is_judged_by_the_ring() -> None:
    assert ev.judge(None, HOUSE) == ev.REFUSED
    assert ev.judge({"ring": HOUSE}, HOUSE) == ev.RIGHT
    assert ev.judge({"ring": GARAGE}, HOUSE) == ev.WRONG
    assert ev.judge({"ring": HOUSE}, "none") == ev.WRONG


def test_the_largest_rule_reads_the_margin_as_the_product_does() -> None:
    cands = [
        {"n": 1, "area_m2": 350.0, "ring": HOUSE, "props": {}},
        {"n": 2, "area_m2": 100.0, "ring": GARAGE, "props": {}},
    ]
    assert ev.by_largest(3.5)({}, {}, cands) == (1, 3.5)
    assert ev.by_largest(3.6)({}, {}, cands)[0] is None


def test_the_sweep_holds_the_shipped_margin_and_its_neighbours() -> None:
    assert pdw.MIN_RATIO in ev.SWEEP_RATIOS
    below = [r for r in ev.SWEEP_RATIOS if r < pdw.MIN_RATIO]
    above = [r for r in ev.SWEEP_RATIOS if r > pdw.MIN_RATIO]
    assert below and above


def test_the_disk_client_writes_what_it_was_told_on_close(tmp_path: Path) -> None:
    # The answers file is the run's record of the public answers; it is written on close
    # even when fewer than FLUSH_EVERY new answers came in.
    path = tmp_path / "answers.json"
    client: Any = ev.disk_client(path)
    client.remembered = {"u?[]": {"features": []}}
    client.asked = 1
    asyncio.run(client.aclose())
    assert ev._read(path) == {"u?[]": {"features": []}}
