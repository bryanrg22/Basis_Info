"""Which wall of the measured building an outside photo shows, and that wall's measured size
carried to the photo (EVAL_REPORT 180).

An engineer's outside photos come with no lens, position or direction in their files (EVAL_REPORT
152.6), so nothing in a photo says which side of the lidar outline it shows. What the package
does say is in words: the engineer names the elevation views ("Property Front", "Property Left
Side", "Property Rear"), and an outside take-off reads them the same way (an estimator's
elevation-by-elevation take-off; ``basis.vision.multiview`` ``outside`` returns ``front``,
``left``, ``right``, ``rear`` for each elevation). Those words are relative to the front. This
module turns them into a compass side of the measured outline:

1. **The front.** The side of the outline that faces the street, taken from where the street
   picture's camera stood (:func:`street_side`): the property capture's street view is a
   panorama on the street in front of the house, with its position recorded (``camera_lat``,
   ``camera_lon``; EVAL_REPORT 145). The side whose outward direction is nearest the bearing
   from the outline's centre to the camera is the front. A camera at the outline's corner
   (the bearing within :data:`CORNER_MARGIN_DEG` of the line between two sides) names no one
   side and is refused (``GEO_PHOTO_CORNER``), as is no camera at all (``GEO_PHOTO_NO_STREET``).
2. **The view's side** (:func:`view_of`): a group's name read for one side word, compass
   (``north`` ... ``west``: the side itself, no front needed) or relative (``front``,
   ``left``, ``right``, ``rear`` or ``back``). Two side words ("Front Left Corner") is a corner
   view and names no wall; a name with none ("Gas Meter") is a detail view.
3. **The tie** (:func:`tie`): ``left`` and ``right`` are the viewer's, standing in front of the
   house and facing it (the appraisal and inspection convention: "left side as viewed from the
   street"), so with the front facing azimuth ``A`` the left side faces ``A + 90``, the right
   ``A - 90`` and the rear ``A + 180``. Checked on the client study's photos, whose engineer
   named the garage-door side "Left Side" (EVAL_REPORT 180.3).

What is carried (:class:`PhotoWall`): the side's width (:func:`basis.geo.facade.sides`), its
own wall height from grade to the main eave (:func:`basis.geo.facade.side_height_m`, EVAL_REPORT
153), their face, and where each came from. Each is a measurement the lidar already made; the tie
only says which of them a photo is of. The height is the ruler a wall photo is sized by (EVAL_REPORT
152) and the width is the check (152.4: a wall that is a whole side agrees with it within 10 %;
a wing or a wall behind a porch does not). Nothing here prices anything.

Pure: no I/O; metres east and north of any origin.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from basis.errors.codes import E
from basis.geo import facade

Point = tuple[float, float]
View = Literal["front", "left", "right", "rear"]
Compass = Literal["north", "east", "south", "west"]
TiedBy = Literal["compass word", "street side"]

# The turn from the front's outward direction to each relative side's (degrees clockwise): the
# viewer stands in front facing the house, so their left is the house's side facing A + 90.
TURN: Final[dict[View, float]] = {"front": 0.0, "left": 90.0, "right": 270.0, "rear": 180.0}
# A camera whose bearing from the outline's centre lies within this of the bisector between two
# sides looks at a corner and names neither. The panorama's published position is off by 4 to 6 m
# (EVAL_REPORT 145.1), 10 to 14 degrees of bearing from a camera 25 m out, so a bearing closer
# to the corner than that could belong to either side. The nine street cameras of section 145
# stood 1.5 to 24.4 degrees off their side's direction (EVAL_REPORT 180.4); none is refused.
CORNER_MARGIN_DEG: Final = 10.0
# A camera this close to the outline's centre (or inside the outline) gives no bearing to trust.
MIN_CAMERA_M: Final = 3.0

_WORDS: Final[dict[str, View | Compass]] = {
    "front": "front",
    "rear": "rear",
    "back": "rear",
    "left": "left",
    "right": "right",
    "north": "north",
    "east": "east",
    "south": "south",
    "west": "west",
}
_WORD: Final = re.compile(r"[a-z]+")
_COMPASS: Final[frozenset[str]] = frozenset({"north", "east", "south", "west"})


@dataclass(frozen=True, slots=True)
class StreetSide:
    """The side of the outline facing the street, or why it is not known."""

    side: str | None  # the compass name of the side (``facade.SIDES``)
    azimuth_deg: float | None  # that side's outward direction
    bearing_deg: float | None  # from the outline's centre to the camera
    off_deg: float | None  # the bearing against the side's direction (0 square on, 45 a corner)
    distance_m: float | None  # from the outline's centre to the camera
    code: str | None = None
    why: str | None = None


@dataclass(frozen=True, slots=True)
class PhotoWall:
    """One outside photo (or photo group) tied to one side of the measured outline, with that
    side's measurements as the lidar has them."""

    name: str  # the photo's or group's name as read
    word: str  # the side word read in it
    tied_by: TiedBy
    side: str  # the compass side of the outline
    azimuth_deg: float
    width_m: float
    wall_height_m: float | None  # the side's own grade to the main eave; None: no eave read
    gross_m2: float | None


def view_of(name: str) -> View | Compass | None:
    """The one side a photo's or group's name says it shows: ``front``, ``left``, ``right``,
    ``rear`` (``back``), or a compass side; ``None`` for no side word ("Gas Meter",
    "Parking Lot") or more than one ("Front Left Corner", "North East"), which is a corner view
    of two walls."""
    words = {_WORDS[w] for w in _WORD.findall(name.lower().replace("_", " ")) if w in _WORDS}
    if len(words) != 1:
        return None
    return next(iter(words))


def _centre(walls: Sequence[Point]) -> Point:
    """The outline's area centroid (its vertex mean where it has no area)."""
    twice = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(walls, [*walls[1:], walls[0]], strict=True):
        cross = x0 * y1 - x1 * y0
        twice += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(twice) < 1e-9:
        return sum(p[0] for p in walls) / len(walls), sum(p[1] for p in walls) / len(walls)
    return cx / (3 * twice), cy / (3 * twice)


def _apart(a: float, b: float) -> float:
    """The angle between two azimuths, 0 to 180."""
    return abs((a - b + 180.0) % 360.0 - 180.0)


def _inside(point: Point, ring: Sequence[Point]) -> bool:
    x, y = point
    inside = False
    for (x0, y0), (x1, y1) in zip(ring, [*ring[1:], ring[0]], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside


def street_side(
    walls: Sequence[Point],
    camera: Point | None,
    *,
    margin_deg: float = CORNER_MARGIN_DEG,
) -> StreetSide:
    """The side of the wall outline (metres east, north) facing the street camera at
    ``camera`` (the same frame). Refused with a code where the camera is missing, inside the
    outline or at its centre, or looks at a corner."""
    if camera is None:
        return StreetSide(
            None, None, None, None, None,
            E.GEO_PHOTO_NO_STREET,
            "the property capture has no street picture with a camera position",
        )  # fmt: skip
    if len(walls) < 3:
        raise ValueError("the outline needs three corners or more")
    if not all(math.isfinite(c) for c in camera):
        raise ValueError("the camera's position must be finite")
    sides = facade.sides(walls)
    cx, cy = _centre(walls)
    dx, dy = camera[0] - cx, camera[1] - cy
    distance = math.hypot(dx, dy)
    if distance < MIN_CAMERA_M or _inside(camera, walls):
        return StreetSide(
            None, None, None, None, distance,
            E.GEO_PHOTO_NO_STREET,
            "the street picture's camera stands inside the building's outline, so it faces "
            "no one side",
        )  # fmt: skip
    bearing = math.degrees(math.atan2(dx, dy)) % 360.0
    name, azimuth, _, _ = min(sides, key=lambda s: _apart(bearing, s[1]))
    off = _apart(bearing, azimuth)
    if off > 45.0 - margin_deg:
        return StreetSide(
            None, azimuth, bearing, off, distance,
            E.GEO_PHOTO_CORNER,
            f"the street picture's camera stands {off:.0f} degrees off the {name} side's "
            f"direction, within {margin_deg:.0f} of the corner, so it names no one side",
        )  # fmt: skip
    return StreetSide(name, azimuth, bearing, off, distance)


def tie(
    name: str,
    walls: Sequence[Point],
    front: StreetSide | None,
    *,
    eave_main_m: float | None = None,
    grades: dict[str, float | None] | None = None,
    grade_rule: facade.SideGradeRule = "line",
) -> PhotoWall | None:
    """The side of the outline a photo named ``name`` shows, with its measurements, or
    ``None``: the name says no one side, a relative word with no known front, or the outline
    has no side there. ``grades`` is each side's ground less the building's (``side_grades``,
    EVAL_REPORT 153) where the gather kept it, and ``grade_rule`` the rule that record was
    read for (:func:`basis.geo.facade.side_grade_rule`)."""
    word = view_of(name)
    if word is None:
        return None
    sides = facade.sides(walls)
    if not sides:
        return None
    if word in _COMPASS:
        want = dict(facade.SIDES)[word]
        tied_by: TiedBy = "compass word"
        # The outline's sides are square to its main axis: the compass word picks the nearest.
        found = min(sides, key=lambda s: _apart(want, s[1]))
        if found[0] != word:
            return None
    else:
        if front is None or front.azimuth_deg is None or front.side is None:
            return None
        want = (front.azimuth_deg + TURN[word]) % 360.0  # type: ignore[index]
        tied_by = "street side"
        found = min(sides, key=lambda s: _apart(want, s[1]))
    side, azimuth, width, _ = found
    height = None
    if eave_main_m is not None and eave_main_m > 0:
        height = facade.side_height_m(eave_main_m, (grades or {}).get(side), grade_rule)
    return PhotoWall(
        name=name,
        word=word,
        tied_by=tied_by,
        side=side,
        azimuth_deg=azimuth,
        width_m=width,
        wall_height_m=height,
        gross_m2=None if height is None else width * height,
    )


def untied(name: str, walls: Sequence[Point], front: StreetSide | None) -> str | None:
    """Why :func:`tie` ties no side to ``name`` (in words), or ``None`` where it ties one."""
    if tie(name, walls, front) is not None:
        return None
    words = {_WORDS[w] for w in _WORD.findall(name.lower().replace("_", " ")) if w in _WORDS}
    if not words:
        return "the name has no side word: a detail view"
    if len(words) > 1:
        return f"the name has {len(words)} side words ({', '.join(sorted(words))}): a corner view"
    word = next(iter(words))
    if word in _COMPASS:
        return f"the measured outline has no side facing {word}"
    return f"'{word}' is relative to the front, and the side facing the street is not known"


def views(front: StreetSide | None, walls: Sequence[Point]) -> dict[str, View]:
    """Each compass side of the outline as an engineer names its elevation (``front``,
    ``left``, ``right``, ``rear``), given the side facing the street; empty without one."""
    if front is None or front.azimuth_deg is None or front.side is None:
        return {}
    out: dict[str, View] = {}
    for name, azimuth, _, _ in facade.sides(walls):
        view = min(TURN, key=lambda v: _apart((front.azimuth_deg or 0.0) + TURN[v], azimuth))
        out[name] = view
    return out


__all__ = [
    "CORNER_MARGIN_DEG",
    "MIN_CAMERA_M",
    "TURN",
    "Compass",
    "PhotoWall",
    "StreetSide",
    "TiedBy",
    "View",
    "street_side",
    "tie",
    "untied",
    "view_of",
    "views",
]
