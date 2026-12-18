"""basis.geo.photo_walls (EVAL_REPORT 180): which side of the measured outline an outside photo
shows. The side facing the street from the street picture's camera, refused at a corner, inside
the outline or with no camera; a name's one side word; the viewer's left and right standing in
front facing the house; a compass word with no front needed; and the side's own measurements
carried. Pure geometry: no photo, no lidar file."""

from __future__ import annotations

import math

import pytest

from basis.errors.codes import E
from basis.geo import facade
from basis.geo import photo_walls as pw

# A house 20 m east-west by 10 m north-south: north and south sides 20 m wide, east and west 10.
HOUSE = [(0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)]
CENTRE = (10.0, 5.0)


def turned(points: list[tuple[float, float]], deg: float) -> list[tuple[float, float]]:
    """Turned clockwise (as azimuths turn) by ``deg`` about the origin."""
    t = math.radians(deg)
    return [
        (x * math.cos(t) + y * math.sin(t), -x * math.sin(t) + y * math.cos(t)) for x, y in points
    ]


def camera_at(bearing_deg: float, distance_m: float = 25.0) -> tuple[float, float]:
    t = math.radians(bearing_deg)
    return CENTRE[0] + distance_m * math.sin(t), CENTRE[1] + distance_m * math.cos(t)


# ------------------------------------------------------------------ the side word in a name


@pytest.mark.parametrize(
    ("name", "word"),
    [
        ("Property Front", "front"),
        ("04_Property Front", "front"),
        ("Property Left Side", "left"),
        ("Property Right Side", "right"),
        ("Property Rear", "rear"),
        ("Back of House", "rear"),
        ("Rear and Back", "rear"),  # two words for one side are one side
        ("North Elevation", "north"),
        ("exterior_east_wall", "east"),
        ("SOUTH", "south"),
    ],
)
def test_a_name_with_one_side_word_says_that_side(name: str, word: str) -> None:
    assert pw.view_of(name) == word


@pytest.mark.parametrize(
    "name",
    [
        "Gas Meter",
        "Parking Lot",
        "Frontage Road",  # a word that starts with a side word is not one
        "Backyard",
        "Front Left Corner",  # two sides: a corner view
        "North East",
        "Front and Rear",
        "",
    ],
)
def test_a_name_with_no_side_word_or_two_says_none(name: str) -> None:
    assert pw.view_of(name) is None


# ------------------------------------------------------------------ the side facing the street


@pytest.mark.parametrize(
    ("bearing", "side"), [(0.0, "north"), (90.0, "east"), (180.0, "south"), (270.0, "west")]
)
def test_the_camera_square_on_names_its_side(bearing: float, side: str) -> None:
    got = pw.street_side(HOUSE, camera_at(bearing))
    assert got.side == side and got.code is None and got.why is None
    assert got.off_deg == pytest.approx(0.0, abs=1e-6)
    assert got.bearing_deg == pytest.approx(bearing % 360.0, abs=1e-6)
    assert got.distance_m == pytest.approx(25.0)
    assert got.azimuth_deg == pytest.approx(dict(facade.SIDES)[side], abs=1e-6)


def test_a_camera_off_the_side_up_to_the_margin_still_names_it() -> None:
    edge = 45.0 - pw.CORNER_MARGIN_DEG
    got = pw.street_side(HOUSE, camera_at(180.0 + edge - 0.01))
    assert got.side == "south" and got.off_deg == pytest.approx(edge - 0.01, abs=1e-6)
    got = pw.street_side(HOUSE, camera_at(180.0 - (edge - 0.01)))
    assert got.side == "south"


@pytest.mark.parametrize("bearing", [45.0, 135.0, 225.0, 315.0, 180.0 + 35.01, 90.0 - 36.0])
def test_a_camera_at_a_corner_is_refused(bearing: float) -> None:
    got = pw.street_side(HOUSE, camera_at(bearing))
    assert got.side is None and got.code == E.GEO_PHOTO_CORNER
    assert got.why is not None and "corner" in got.why
    assert got.off_deg is not None and got.off_deg > 45.0 - pw.CORNER_MARGIN_DEG


def test_the_margin_is_a_setting_of_the_call() -> None:
    assert pw.street_side(HOUSE, camera_at(215.0), margin_deg=5.0).side == "south"
    assert pw.street_side(HOUSE, camera_at(215.0), margin_deg=15.0).code == E.GEO_PHOTO_CORNER


def test_no_camera_is_refused_with_its_own_code() -> None:
    got = pw.street_side(HOUSE, None)
    assert got.side is None and got.code == E.GEO_PHOTO_NO_STREET
    assert got.bearing_deg is None and got.distance_m is None


@pytest.mark.parametrize("camera", [(10.0, 5.0), (11.0, 6.0), (2.0, 2.0), (19.0, 9.0)])
def test_a_camera_inside_the_outline_or_at_its_centre_is_refused(
    camera: tuple[float, float],
) -> None:
    got = pw.street_side(HOUSE, camera)
    assert got.side is None and got.code == E.GEO_PHOTO_NO_STREET
    assert got.why is not None and "inside" in got.why


def test_a_camera_close_outside_an_l_still_names_a_side() -> None:
    # An L: the notch at the north-east is outside the outline, its bearing from the centroid
    # north-east-ish; the rule is the bearing from the centre, never which wall is nearest.
    ell = [(0.0, 0.0), (20.0, 0.0), (20.0, 5.0), (10.0, 5.0), (10.0, 10.0), (0.0, 10.0)]
    got = pw.street_side(ell, (10.0, -20.0))
    assert got.side == "south"


def test_a_turned_house_names_its_sides_along_its_walls() -> None:
    walls = turned(HOUSE, 30.0)
    cx, cy = pw._centre(walls)
    t = math.radians(30.0 + 180.0)  # straight out of the turned house's south wall
    got = pw.street_side(walls, (cx + 25 * math.sin(t), cy + 25 * math.cos(t)))
    assert got.side == "south" and got.off_deg == pytest.approx(0.0, abs=1e-6)
    assert got.azimuth_deg == pytest.approx(210.0, abs=1e-6)


def test_bad_inputs_are_refused_loudly() -> None:
    with pytest.raises(ValueError):
        pw.street_side(HOUSE[:2], (0.0, -20.0))
    with pytest.raises(ValueError):
        pw.street_side(HOUSE, (math.nan, -20.0))
    with pytest.raises(ValueError):
        pw.street_side(HOUSE, (math.inf, -20.0))


# ------------------------------------------------------------------ the tie


def front(side: str) -> pw.StreetSide:
    got = pw.street_side(HOUSE, camera_at(dict(facade.SIDES)[side]))
    assert got.side == side
    return got


@pytest.mark.parametrize(
    ("street", "expected"),
    [
        # Standing south of the house facing north, the viewer's left is the west.
        ("south", {"front": "south", "left": "west", "right": "east", "rear": "north"}),
        # The client study: the front north, the engineer's "Left Side" the east (180.3).
        ("north", {"front": "north", "left": "east", "right": "west", "rear": "south"}),
        ("east", {"front": "east", "left": "south", "right": "north", "rear": "west"}),
        ("west", {"front": "west", "left": "north", "right": "south", "rear": "east"}),
    ],
)
def test_relative_words_turn_from_the_front_as_the_viewer_sees_them(
    street: str, expected: dict[str, str]
) -> None:
    f = front(street)
    for word, side in expected.items():
        got = pw.tie(f"Property {word.title()} Side", HOUSE, f)
        assert got is not None and got.side == side and got.word == word, word
        assert got.tied_by == "street side"
    assert pw.views(f, HOUSE) == {v: k for k, v in expected.items()}


def test_a_relative_word_with_no_front_ties_nothing() -> None:
    assert pw.tie("Property Front", HOUSE, None) is None
    refused = pw.street_side(HOUSE, camera_at(45.0))
    assert pw.tie("Property Front", HOUSE, refused) is None
    assert pw.views(refused, HOUSE) == {}
    assert pw.views(None, HOUSE) == {}


def test_a_compass_word_needs_no_front() -> None:
    for side in ("north", "east", "south", "west"):
        got = pw.tie(f"{side.title()} Elevation", HOUSE, None)
        assert got is not None and got.side == side and got.tied_by == "compass word"


def test_a_compass_word_on_a_turned_house_takes_the_side_nearest_it() -> None:
    walls = turned(HOUSE, 30.0)
    got = pw.tie("North Elevation", walls, None)
    assert got is not None and got.side == "north"
    assert got.azimuth_deg == pytest.approx(30.0, abs=1e-6)


def test_the_side_s_measurements_are_carried() -> None:
    got = pw.tie("Property Front", HOUSE, front("south"), eave_main_m=3.0)
    assert got is not None
    assert got.width_m == pytest.approx(20.0)
    assert got.wall_height_m == pytest.approx(3.0)
    assert got.gross_m2 == pytest.approx(60.0)
    side = pw.tie("Property Left Side", HOUSE, front("south"), eave_main_m=3.0)
    assert side is not None and side.width_m == pytest.approx(10.0)


def test_a_side_on_lower_ground_carries_its_own_taller_wall() -> None:
    grades = {"south": -1.2, "north": 0.3, "east": None}
    f = front("south")
    got = pw.tie("Property Front", HOUSE, f, eave_main_m=3.0, grades=grades)
    assert got is not None and got.wall_height_m == pytest.approx(4.2)  # 153: eave less grade
    rear = pw.tie("Property Rear", HOUSE, f, eave_main_m=3.0, grades=grades)
    assert rear is not None and rear.wall_height_m == pytest.approx(3.0)  # under 0.5 m: the eave
    right = pw.tie("Property Right Side", HOUSE, f, eave_main_m=3.0, grades=grades)
    assert right is not None and right.wall_height_m == pytest.approx(3.0)  # not read: the eave
    # Grounds stored for the ramp (EVAL_REPORT 200): 0.3 m takes a fifth of itself.
    ramp = pw.tie("Property Rear", HOUSE, f, eave_main_m=3.0, grades=grades, grade_rule="ramp")
    assert ramp is not None and ramp.wall_height_m == pytest.approx(3.0 - 0.2 * 0.3)
    same = pw.tie("Property Front", HOUSE, f, eave_main_m=3.0, grades=grades, grade_rule="ramp")
    assert same is not None and same.wall_height_m == pytest.approx(4.2)


@pytest.mark.parametrize("eave", [None, 0.0, -1.0])
def test_no_eave_carries_no_height(eave: float | None) -> None:
    got = pw.tie("Property Front", HOUSE, front("south"), eave_main_m=eave)
    assert got is not None and got.wall_height_m is None and got.gross_m2 is None


@pytest.mark.parametrize(
    ("name", "street", "part"),
    [
        ("Gas Meter", "south", "detail view"),
        ("Front Left Corner", "south", "corner view"),
        ("Property Front", None, "not known"),
        ("Property Rear", "corner", "not known"),
    ],
)
def test_every_untied_name_says_why(name: str, street: str | None, part: str) -> None:
    f = None
    if street == "corner":
        f = pw.street_side(HOUSE, camera_at(45.0))
    elif street is not None:
        f = front(street)
    assert pw.tie(name, HOUSE, f) is None
    why = pw.untied(name, HOUSE, f)
    assert why is not None and part in why


def test_a_tied_name_has_no_reason() -> None:
    assert pw.untied("Property Front", HOUSE, front("south")) is None
    assert pw.untied("West Elevation", HOUSE, None) is None
