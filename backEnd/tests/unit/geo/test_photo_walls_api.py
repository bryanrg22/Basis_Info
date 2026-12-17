"""The property route's photo walls (``GEO_PHOTO_WALLS``, EVAL_REPORT 180) as the API shows
them: the side facing the street from the street picture's camera in the same plane as the
sides, each side's view and outside photo groups, the untied groups with their reasons, the
street picture's date, and a shell with no outline left as it was. Pure: no database."""

from __future__ import annotations

import math
import uuid
from datetime import date

import pytest

from basis.api.routes.property_public import _lidar_out, _shell_out, photo_walls_out
from basis.domain import traced
from basis.errors.codes import E
from basis.geo import source_dates

LAT, LON = 38.87, -77.43


def offset(east_m: float, north_m: float) -> tuple[float, float]:
    """The ``(lon, lat)`` this far east and north of the ring's first corner."""
    m, n = traced.radii(LAT)
    return (
        LON + math.degrees(east_m / (n * math.cos(math.radians(LAT)))),
        LAT + math.degrees(north_m / m),
    )


def ring(w: float = 20.0, h: float = 10.0) -> list[list[float]]:
    return [list(offset(x, y)) for x, y in ((0, 0), (w, 0), (w, h), (0, h))]


def shell() -> dict[str, object]:
    got = _shell_out({"code": None, "wall_outline": ring(), "eave_main_m": 3.0})
    assert got is not None
    return got


ROOMS = {
    name: uuid.uuid4()
    for name in (
        "Property Front",
        "Property Left Side",
        "Property Right Side",
        "Property Rear",
        "North Elevation",
        "Gas Meter",
        "Front Left Corner",
    )
}
GROUPS = list((rid, name) for name, rid in ROOMS.items())
TAKEN = source_dates.day("street-src", source_dates.STREET, date(2023, 5, 2), "published", "x")


def by_side(s: dict[str, object]) -> dict[str, dict[str, object]]:
    return {str(side["side"]): side for side in s["sides"]}  # type: ignore[attr-defined, index]


def test_a_camera_on_the_south_street_ties_every_named_side() -> None:
    s = shell()
    photo_walls_out(s, offset(10.0, -20.0), TAKEN, GROUPS)
    street = s["street"]
    assert isinstance(street, dict)
    assert street["side"] == "south" and street["code"] is None
    assert street["off_deg"] == pytest.approx(0.0, abs=0.2)
    assert street["distance_m"] == pytest.approx(25.0, abs=0.2)
    assert street["taken"]["start"] == "2023-05-02"
    sides = by_side(s)
    expected = {"south": "front", "west": "left", "east": "right", "north": "rear"}
    for side, view in expected.items():
        assert sides[side]["view"] == view
        assert sides[side]["faces_street"] is (side == "south")
    names = {k: [g["name"] for g in v["photo_groups"]] for k, v in sides.items()}  # type: ignore[attr-defined]
    assert names == {
        "south": ["Property Front"],
        "west": ["Property Left Side"],
        "east": ["Property Right Side"],
        "north": ["Property Rear", "North Elevation"],
    }
    north = {g["name"]: g["tied_by"] for g in sides["north"]["photo_groups"]}  # type: ignore[attr-defined]
    assert north == {"Property Rear": "street side", "North Elevation": "compass word"}
    untied = {g["name"]: g["why"] for g in s["photo_groups_untied"]}  # type: ignore[attr-defined]
    assert set(untied) == {"Gas Meter", "Front Left Corner"}
    assert "detail" in untied["Gas Meter"] and "corner" in untied["Front Left Corner"]
    # The sides' own measurements are untouched.
    assert sides["south"]["width_m"] == pytest.approx(20.0, rel=1e-6)


def test_no_street_picture_ties_only_compass_words_and_says_why() -> None:
    s = shell()
    photo_walls_out(s, None, None, GROUPS)
    street = s["street"]
    assert isinstance(street, dict)
    assert street["side"] is None and street["code"] == E.GEO_PHOTO_NO_STREET
    assert street["taken"] is None
    sides = by_side(s)
    assert all(v["view"] is None and v["faces_street"] is None for v in sides.values())
    assert [g["name"] for g in sides["north"]["photo_groups"]] == ["North Elevation"]  # type: ignore[attr-defined]
    untied = {g["name"]: g["why"] for g in s["photo_groups_untied"]}  # type: ignore[attr-defined]
    assert "not known" in untied["Property Front"] and "not known" in untied["Property Rear"]
    assert len(untied) == 6


def test_a_camera_at_a_corner_is_refused_and_ties_no_relative_word() -> None:
    s = shell()
    photo_walls_out(s, offset(10.0 + 30.0, 5.0 - 30.0), TAKEN, GROUPS)  # south-east, 45 degrees
    street = s["street"]
    assert isinstance(street, dict)
    assert street["side"] is None and street["code"] == E.GEO_PHOTO_CORNER
    assert street["taken"]["start"] == "2023-05-02"  # the picture is still dated
    assert all(v["faces_street"] is None for v in by_side(s).values())


def test_a_shell_with_no_outline_is_left_as_it_was() -> None:
    refused = _shell_out({"code": E.GEO_SHELL_WALLS_UNREAD, "wall_outline": []})
    assert refused is not None
    before = dict(refused)
    photo_walls_out(refused, offset(10.0, -20.0), TAKEN, GROUPS)
    assert refused == before


def test_the_lidar_out_validates_and_stays_as_before_without_the_inputs() -> None:
    summary = {
        "project": "XX_2018",
        "year": 2018,
        "points": 1,
        "density_per_m2": 1.0,
        "building": None,
        "code": None,
        "credit": "USGS 3DEP",
        "terms_class": "public-domain",
        "terms_url": "https://www.usgs.gov/",
        "shell": {"code": None, "wall_outline": ring(), "eave_main_m": 3.0},
    }
    off = _lidar_out(summary)
    assert off is not None and off.shell is not None
    assert off.shell.street is None and off.shell.photo_groups_untied == []
    assert all(s.view is None and s.photo_groups == [] for s in off.shell.sides)
    unknown = source_dates.unknown("street-src", source_dates.STREET, "no date was read")
    on = _lidar_out(summary, None, (offset(10.0, -20.0), unknown, GROUPS))
    assert on is not None and on.shell is not None and on.shell.street is not None
    assert on.shell.street.side == "south"
    assert on.shell.street.taken is not None and on.shell.street.taken.precision == "unknown"
    south = next(s for s in on.shell.sides if s.side == "south")
    assert south.view == "front" and south.faces_street is True
    assert [g.room_id for g in south.photo_groups] == [ROOMS["Property Front"]]
