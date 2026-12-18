"""Window and door counts per side of the building, from the photos of each side
(EVAL_REPORT 191, ``COUNTED_SIDES``).

Today an opening's count from outside is the room step's count of every outside photo group,
the groups added (:mod:`basis.domain.counted_items`): one wall photographed in two groups is
counted twice, and the windows a group named for a meter or a parking lot shows are added to
the ones its wall's own group shows. Section 191 measured how one side's photos should become
that side's count against what the building has (the client study, 11 stored readings; the
HABS walls with measured drawings, 7) and the largest count of any one photo of the side won:
one photo cannot show more of a wall than the wall has, and the engineer's package names the
photos of each elevation ("Property Front", "Property Left Side"), the estimator's take-off
unit (IRS Publication 5653 chapter 6.F: openings are counted from the exterior elevations).

:func:`by_side` reads, for one study revision, every outside photo's own count (the per-photo
rows) and the side its group's name says it shows (:func:`basis.geo.photo_walls.view_of`):

* **A side's count** is the largest count of any one of its photos (:func:`side_max`). Every
  count names its photos (document, file, group, the photo's own count) and the side.
* **A photo tied to no side** (a group named "Gas Meter", "Parking Lot", a corner view of two
  walls) adds nothing: its openings are taken to be on the sides counted. Its group and count
  are kept (:attr:`SideCount.untied`) and said on the row, because that premise can be wrong:
  on the client study the side porch's windows are shown best by the parking-lot photo.
* **A side no photo shows** is never filled: it is named (:attr:`SideCount.missing`) and the
  row says so. The sides expected are the four elevations in the vocabulary the groups use
  (front, left, right, rear; or north, east, south, west).

The rule stands aside (``None`` with the reason) when no outside photo ties to a side (an
upload of ``IMG_1234`` files), when the groups mix relative and compass words (which side is
"north" of the front is not known here), and, per label, when a photo tied to no side shows
more of it than all the sides together (the sides are then not the whole outside).

Pure: no I/O.
"""

from __future__ import annotations

import statistics
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from basis.geo import photo_walls

# The kinds of opening counted per side: windows, doors (an exterior door), garage doors.
KINDS: Final[tuple[str, ...]] = ("window", "door", "garage")
RULE: Final = "side_max"
# ``takeoffs.inputs["counted_once"]["by_side"]`` on the row that carries an opening's count.
INPUT: Final = "by_side"
# The four elevations in each vocabulary the engineer's group names use.
RELATIVE: Final[tuple[str, ...]] = ("front", "left", "right", "rear")
COMPASS: Final[tuple[str, ...]] = ("north", "east", "south", "west")
# Review reasons on the carrying row (the catalogue's ASSETS_MEASURE_SIDE_NOT_PHOTOGRAPHED and
# CHECK_COUNT_UNTIED_VIEWS): ``<reason>:<sides or groups>``.
MISSING_REASON: Final = "measure:SIDE_NOT_PHOTOGRAPHED"
UNTIED_REASON: Final = "site:COUNT_UNTIED_VIEWS"


def side_max(counts: Sequence[int]) -> int:
    """A side's count from its photos' counts: the largest. One photo cannot show more of a
    wall than the wall has."""
    return max(counts, default=0)


def side_median(counts: Sequence[int]) -> int:
    """A side's count from its photos' counts: the median, half up (measured, not used:
    EVAL_REPORT 191)."""
    if not counts:
        return 0
    return int(statistics.median(counts) + 0.5)


@dataclass(frozen=True, slots=True)
class SidePhoto:
    """One outside photo: its document, file name, the photo group it is in, and its own
    count per takeoff key (the per-photo rows). ``uploaded``: the day it was uploaded (the
    files carry no date taken: section 152.6)."""

    document: uuid.UUID
    file: str
    group: str
    counts: Mapping[str, int]
    uploaded: date | None = None


@dataclass(frozen=True, slots=True)
class Side:
    """One side's count of one label: the largest of its photos'."""

    side: str
    count: int
    photos: tuple[SidePhoto, ...]

    def record(self, key: str) -> dict[str, Any]:
        return {
            "side": self.side,
            "count": self.count,
            "photos": [
                {
                    "document": str(p.document),
                    "file": p.file,
                    "group": p.group,
                    "count": int(p.counts.get(key, 0)),
                    # The source date: the photos' files carry none (152.6); the upload day
                    # is the latest the photo can have been taken.
                    "taken": None,
                    "uploaded": None if p.uploaded is None else p.uploaded.isoformat(),
                }
                for p in self.photos
            ],
        }


@dataclass(frozen=True, slots=True)
class SideCount:
    """One label's count from outside, by side."""

    key: str
    sides: tuple[Side, ...]
    missing: tuple[str, ...]
    # Outside groups tied to no side that show the label: (group, the largest count of its
    # photos), in the groups' order.
    untied: tuple[tuple[str, int], ...]

    @property
    def count(self) -> int:
        return sum(s.count for s in self.sides)

    def record(self) -> dict[str, Any]:
        return {
            "rule": RULE,
            "count": self.count,
            "sides": [s.record(self.key) for s in self.sides],
            "missing": list(self.missing),
            "untied": [{"group": g, "count": n} for g, n in self.untied],
        }

    def words(self) -> str:
        """The count in words for the carrying row's formula."""
        parts = []
        for s in self.sides:
            n = len(s.photos)
            many = f"the largest of {n} photos" if n > 1 else "1 photo"
            parts.append(f"{s.side} {s.count} ({many})")
        said = f"by side, the largest count of any one photo of each: {', '.join(parts)}"
        if self.missing:
            said += f"; no photo of the {', '.join(self.missing)}: not counted"
        if self.untied:
            groups = ", ".join(f'"{g}" {n}' for g, n in self.untied)
            said += f"; groups tied to no side ({groups}) taken to show the sides counted"
        return said

    def reasons(self) -> list[str]:
        """The review reasons on the row that carries the count."""
        out = []
        if self.missing:
            out.append(f"{MISSING_REASON}:{', '.join(self.missing)}")
        if self.untied:
            out.append(f"{UNTIED_REASON}:{', '.join(g for g, _ in self.untied)}")
        return out


@dataclass(frozen=True, slots=True)
class BySide:
    """What :func:`by_side` found: each label's count (``counts``), or why the rule stands
    aside for the study (``aside``) or for a label (``aside_keys``)."""

    counts: dict[str, SideCount]
    aside: str | None = None
    aside_keys: dict[str, str] | None = None

    def stood_aside(self, key: str) -> str | None:
        if self.aside is not None:
            return self.aside
        return (self.aside_keys or {}).get(key)


def _expected(views: Iterable[str]) -> tuple[str, ...] | None:
    """The four elevations of the vocabulary the views use; None when they mix both."""
    words = set(views)
    relative = bool(words & set(RELATIVE))
    compass = bool(words & set(COMPASS))
    if relative and compass:
        return None
    return COMPASS if compass else RELATIVE


def by_side(photos: Sequence[SidePhoto], keys: Iterable[str]) -> BySide:
    """Each label's count from outside, by side, from every outside photo of a revision (in
    any order: the result does not depend on it)."""
    ordered = sorted(photos, key=lambda p: (p.group, p.file, str(p.document)))
    tied: dict[str, list[SidePhoto]] = {}
    untied: dict[str, list[SidePhoto]] = {}
    for photo in ordered:
        view = photo_walls.view_of(photo.group)
        if view is None:
            untied.setdefault(photo.group, []).append(photo)
        else:
            tied.setdefault(str(view), []).append(photo)
    if not tied:
        return BySide({}, aside="no outside photo group is named for a side of the building")
    expected = _expected(tied)
    if expected is None:
        return BySide(
            {},
            aside="the outside groups name sides both ways (front/left/right/rear and compass)",
        )
    order = {side: n for n, side in enumerate(expected)}
    sides_seen = sorted(tied, key=lambda s: order.get(s, len(order)))
    missing = tuple(s for s in expected if s not in tied)
    counts: dict[str, SideCount] = {}
    aside_keys: dict[str, str] = {}
    for key in dict.fromkeys(keys):
        sides = tuple(
            Side(
                side,
                side_max([int(p.counts.get(key, 0)) for p in tied[side]]),
                tuple(tied[side]),
            )
            for side in sides_seen
        )
        loose = tuple(
            (group, side_max([int(p.counts.get(key, 0)) for p in shown]))
            for group, shown in untied.items()
        )
        loose = tuple((g, n) for g, n in loose if n > 0)
        total = sum(s.count for s in sides)
        if loose and max(n for _, n in loose) > total:
            group, n = max(loose, key=lambda gn: gn[1])
            aside_keys[key] = (
                f'"{group}" shows {n}, more than the sides named together ({total}): the sides '
                "photographed are not the whole outside"
            )
            continue
        counts[key] = SideCount(key, sides, missing, loose)
    return BySide(counts, aside_keys=aside_keys or None)


__all__ = [
    "COMPASS",
    "INPUT",
    "KINDS",
    "MISSING_REASON",
    "RELATIVE",
    "RULE",
    "UNTIED_REASON",
    "BySide",
    "Side",
    "SideCount",
    "SidePhoto",
    "by_side",
    "side_max",
    "side_median",
]
