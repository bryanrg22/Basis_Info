"""EVAL_REPORT 183: the street picture's camera position and month from the page's own lookup
(:func:`basis.capture.street.read_taken`), and the month as the capture stores it
(:func:`basis.capture.street.month_of`).

The lookup answers are built here in the layout section 145.2 found (``[1][0][1][1]`` the id,
``[1][0][5][0][1][0][2:4]`` latitude and longitude, ``[1][0][6][7][0:2]`` year and month);
the run of section 183 read the 18 real answers section 145 captured (private).
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from basis.capture.street import FIRST_STREET_YEAR, Taken, month_of, read_taken

PANO = "AbCdEfGhIjKlMnOpQrStUv"


def answer(
    pano_id: str = PANO,
    lat: Any = 43.8505,
    lon: Any = -103.19993,
    year: Any = 2025,
    month: Any = 10,
    *,
    prefix: bool = True,
    drop: str | None = None,
) -> bytes:
    position = [[None, None, lat, lon], [1234.5, None, 1200.0], [90.0, 90.0, 0.0]]
    place = [None, position]
    root: list[Any] = [None, [None, pano_id], None, None, None, [place], None]
    root[6] = [None] * 7 + [[year, month]]
    if drop == "date":
        root[6] = [None] * 7
    if drop == "position":
        place[1] = []
    if drop == "month":  # a panorama dated to the year only (the metadata's coarser dates)
        root[6] = [None] * 7 + [[year]]
    text = json.dumps([[None], [root]])
    return ((")]}'\n" if prefix else "") + text).encode()


def test_the_position_and_month_are_read_from_the_page_answer() -> None:
    taken = read_taken(answer(), PANO, this_year=2026)
    assert taken == Taken(PANO, 43.8505, -103.19993, 2025, 10)
    assert taken is not None and taken.month_text == "2025-10"
    # the guard line is optional: the page's own fetch keeps it, a stored copy may not
    assert read_taken(answer(prefix=False), PANO, this_year=2026) == taken


def test_another_panoramas_answer_is_not_used() -> None:
    assert read_taken(answer(pano_id="ZzZzZzZzZzZzZzZzZzZzZz"), PANO, this_year=2026) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"year": FIRST_STREET_YEAR - 1},
        {"year": 2027},
        {"month": 0},
        {"month": 13},
        {"year": "twenty"},
        {"lat": 91.0},
        {"lon": -181.0},
        {"lat": 0.0, "lon": 0.0},
        {"lat": None},
        {"drop": "date"},
        {"drop": "position"},
        {"drop": "month"},
    ],
)
def test_an_answer_with_an_impossible_or_missing_field_gives_nothing(
    fields: dict[str, Any],
) -> None:
    assert read_taken(answer(**fields), PANO, this_year=2026) is None


def test_the_first_and_this_year_are_both_taken() -> None:
    assert read_taken(answer(year=FIRST_STREET_YEAR), PANO, this_year=2026) is not None
    assert read_taken(answer(year=2026, month=12), PANO, this_year=2026) is not None


@pytest.mark.parametrize(
    "body", [b"", b")]}'\n", b"not json", b")]}'\n[]", b"[[1]]", b")]}'\n[[1],[[1]]]"]
)
def test_an_answer_of_another_shape_gives_nothing(body: bytes) -> None:
    assert read_taken(body, PANO, this_year=2026) is None


@pytest.mark.parametrize(
    ("text", "month"),
    [
        ("2026-09", (2026, 9)),
        ("2007-01", (2007, 1)),
        ("2026-13", None),
        ("2026-00", None),
        ("8/4/2026", None),
        ("2026-9", None),
        (" 2026-09", None),
        ("2026-09-01", None),
        ("２０２６-09", None),
        ("", None),
        (None, None),
    ],
)
def test_the_stored_month_is_read_back_and_nothing_else(
    text: str | None, month: tuple[int, int] | None
) -> None:
    assert month_of(text) == month
