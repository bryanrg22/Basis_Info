"""The dwelling tier of the placement check (``CAPTURE_PIN_DWELLING``, EVAL_REPORT 182; off).

The placement check (:mod:`basis.geo.pin_check`, EVAL_REPORT 140) refuses when two or more
building footprints near the search's pin carry the typed address and no address point says
which: the records disagree. The federal footprint layer makes that common by construction.
USA Structures gives a building the address of the address point inside it, else the address
of the lot its centre stands on, so a house, its detached garage and its shed all carry the
lot's address (Yang et al. 2024, Sci Data 11:502). Section 177 counted 25 such refusals among
its 48.

**The standard.** Parcel data vendors mark one building per lot as the primary one, and the
published marker is the largest footprint on the lot (Regrid's matched buildings carry "an
indicator of the largest building on a parcel"). The address-point standards (NENA's site and
structure address points, the National Address Database's ``Placement``) put the point on the
primary structure where they can, which is why an address point that names a building is
trusted first. USA Structures' own occupancy fields (``OCC_CLS``, ``PRIM_OCC``) come from the
lot's land use, so every building on a lot carries the same class, and its outbuilding field
(``OUTBLDG``) is not filled; section 182 measured both and neither tells the buildings of one
lot apart.

**The rule** (section 182 compares every alternative on labelled cases):

1. Asked only where the check refused because two or more footprints of
   :data:`basis.geo.pin_check.MIN_BUILDING_M2` or more near the pin carry the typed address
   (codes 028 and 030 with several carrying), never where two address points carry it (029:
   two places), never over a building a record named, never for a line without a house number.
2. The footprints recording the typed house number round the carrying ones are read once
   more, far enough to hold every building the layer could have given this address
   (:func:`second_read`), because a read round the search's pin can miss one (a barn 170 m
   from the house).
3. Carrying buildings farther apart than one lot can hold (:data:`SPREAD_M`) are two places:
   refused (``GEO_PIN_DWELLING_SPREAD``).
4. The largest carrying building is the dwelling only when it is at least :data:`MIN_RATIO`
   times the next largest (``GEO_PIN_DWELLING_CLOSE`` otherwise). In the labelled cases a barn
   or a metal shop was the largest building at up to 2.9 times the house, so a smaller margin
   names barns; 3.5 leaves a fifth above the largest such barn. A wrong building is worse than
   a refusal.
5. The answer is stored on the check as ``dwelling``, with the rule, the areas and the margin.
   A refusal leaves the check's own refusal in place (the pin stays where the search put it)
   with this tier's reason and code beside it.

Section 182 also measured the building nearest the typed street (the Census Bureau's road
lines) as a second condition: it caught no wrong building the size margin let through (a barn
that outgrew the house stood nearer the street than the house did) and refused right ones, so
it is not part of the rule.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import structures
from basis.geo.http import PoliteClient, SourceError

#: USA Structures gives a building an address only "within the same parcel and also within 350
#: feet of [the] address point" (Yang et al. 2024): every building carrying one address lies
#: within this of the one point that gave it.
ADDRESS_REACH_M: Final = 107.0
#: Two buildings carrying the address farther apart than this cannot share one point within
#: :data:`ADDRESS_REACH_M` of both: they are two places carrying it.
SPREAD_M: Final = 2 * ADDRESS_REACH_M
#: The widest the second read goes (a radius, metres). It asks only for footprints whose
#: recorded address starts with the typed house number, so the answer stays a few buildings.
READ_CAP_M: Final = 400.0
#: The rule section 182 chose: no wrong building on either labelled set, and a fifth above the
#: largest barn-to-house ratio seen (2.9).
RULE: Final = "largest"
MIN_RATIO: Final = 3.5


@dataclass(frozen=True, slots=True)
class DwellingRule:
    """The largest carrying building, when at least ``min_ratio`` times the next largest."""

    min_ratio: float = MIN_RATIO
    name: str = RULE


DEFAULT: Final = DwellingRule()


@dataclass(frozen=True, slots=True)
class DwellingPick:
    """The building the tier names, or why none: the carrying buildings (largest first) and the
    margin the rule decided on (``ratio``: the largest's area over the next's)."""

    footprint: pc.Footprint | None
    candidates: tuple[pc.Footprint, ...] = ()
    ratio: float | None = None
    spread_m: float | None = None
    why: str | None = None
    code: str | None = None
    rule: DwellingRule = DEFAULT


def ordered(footprints: Iterable[pc.Footprint]) -> tuple[pc.Footprint, ...]:
    """Each footprint once, largest first (equal areas in a fixed order: the ring)."""
    return tuple(sorted(dict.fromkeys(footprints), key=lambda f: (-f.area_m2, f.ring)))


def carrying(footprints: Sequence[pc.Footprint], key: str) -> list[pc.Footprint]:
    """The footprints carrying the typed address, :data:`pc.MIN_BUILDING_M2` or larger, each
    once, largest first."""
    return list(
        ordered(f for f in footprints if f.address_key == key and f.area_m2 >= pc.MIN_BUILDING_M2)
    )


def wants_dwelling(
    decision: pc.Decision,
    found: pc.AddressPoint | None,
    footprints: Sequence[pc.Footprint],
    key: str,
) -> bool:
    """Whether the check refused because several footprints carry the typed address (and
    nothing else disagrees): the one refusal this tier may answer."""
    return (
        decision.status == "refused"
        and decision.code in (E.GEO_PIN_NO_ADDRESS_POINT, E.GEO_PIN_OFF_BUILDING)
        and (found is None or found.code != E.GEO_PIN_AMBIGUOUS)
        and len(carrying(footprints, key)) >= 2
    )


def _centre(cands: Sequence[pc.Footprint]) -> tuple[float, float]:
    xs = [p[0] for f in cands for p in f.ring]
    ys = [p[1] for f in cands for p in f.ring]
    return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)


def spread_m(cands: Sequence[pc.Footprint]) -> float:
    """The greatest distance between two carrying buildings' interior points, metres."""
    points = [pc.interior_point(f.ring) for f in cands]
    return max(
        (pc.ground_m(a, b) for i, a in enumerate(points) for b in points[i + 1 :]), default=0.0
    )


def second_read(cands: Sequence[pc.Footprint]) -> tuple[tuple[float, float], float]:
    """Where and how far the footprints are read again: round the carrying buildings' box
    centre, out to :data:`SPREAD_M` beyond the farthest corner (at most :data:`READ_CAP_M`).
    The address point the layer gave the address from lies within :data:`ADDRESS_REACH_M` of
    every building carrying it, so another such building lies within twice that of any one:
    a barn 170 m from the house, across a field from a point between them (EVAL_REPORT 182)."""
    centre = _centre(cands)
    reach = max(pc.ground_m(centre, p) for f in cands for p in f.ring)
    return centre, min(reach + SPREAD_M, READ_CAP_M)


_NUMBER_TEXT: Final = re.compile(r"[0-9A-Z][0-9A-Z/-]*")


def number_where(number: str) -> str | None:
    """The second read's attribute clause: footprints whose recorded address (``PROP_ADDR``,
    "805 EXAMPLE DR") starts with the typed house number. None when the number holds anything
    but digits, letters, ``-`` and ``/`` (it is never put in a query then)."""
    text = number.strip().upper()
    if not _NUMBER_TEXT.fullmatch(text):
        return None
    return f"PROP_ADDR LIKE '{text} %'"


def pick(cands: Sequence[pc.Footprint], rule: DwellingRule = DEFAULT) -> DwellingPick:
    """Steps 3 and 4 of the rule (module docstring) on the carrying buildings."""
    got = ordered(cands)
    if len(got) < 2:
        raise ValueError("the dwelling tier needs two or more carrying buildings")
    spread = round(spread_m(got), 1)
    first, second = got[0], got[1]
    ratio = round(first.area_m2 / second.area_m2, 3) if second.area_m2 > 0 else math.inf
    if spread > SPREAD_M:
        return DwellingPick(
            None,
            got,
            ratio,
            spread,
            why=f"buildings carrying the typed address stand {spread:.0f} m apart: two places",
            code=E.GEO_PIN_DWELLING_SPREAD,
            rule=rule,
        )
    if ratio < rule.min_ratio:
        return DwellingPick(
            None,
            got,
            ratio,
            spread,
            why=f"{len(got)} buildings carry the typed address and the largest "
            f"({first.area_m2:.0f} m2) is only {ratio:.2f} times the next "
            f"({second.area_m2:.0f} m2; {rule.min_ratio:g} needed)",
            code=E.GEO_PIN_DWELLING_CLOSE,
            rule=rule,
        )
    return DwellingPick(first, got, ratio, spread, rule=rule)


async def dwelling_tie(
    client: PoliteClient,
    key: str,
    number: str,
    footprints: Sequence[pc.Footprint],
    outcomes: list[dict[str, Any]],
    rule: DwellingRule = DEFAULT,
) -> tuple[DwellingPick, list[pc.Footprint]]:
    """The dwelling among the footprints carrying ``key`` (module docstring): the second read
    (footprints recording the typed house ``number``, :func:`second_read`), then :func:`pick`.
    Returns the pick and the footprints with the second read merged in. A second read that
    fails is recorded in ``outcomes`` and refuses (``GEO_PIN_DWELLING_UNREAD``): an incomplete
    set could miss the largest."""
    cands = carrying(footprints, key)
    centre, radius = second_read(cands)
    where = number_where(number)
    started = time.monotonic()
    try:
        if where is None:
            raise SourceError(E.GEO_SOURCE_BAD_RESPONSE, "the house number cannot be queried")
        more = await pc.footprints_near(client, centre, radius, where=where)
    except SourceError as exc:
        outcomes.append(pc._outcome(structures.SOURCE, started, "failed", exc.code))
        return (
            DwellingPick(
                None,
                tuple(cands),
                why="the footprints round the buildings carrying the address could not be read",
                code=E.GEO_PIN_DWELLING_UNREAD,
                rule=rule,
            ),
            list(footprints),
        )
    outcomes.append(pc._outcome(structures.SOURCE, started, "ok" if more else "none"))
    merged = pc.merge_footprints(footprints, more)
    return pick(carrying(merged, key), rule), merged


def record(got: DwellingPick) -> dict[str, Any]:
    """The tier's answer as stored on the check (``placement_check.dwelling``)."""
    areas = [round(f.area_m2, 1) for f in got.candidates]
    return {
        "tied": got.footprint is not None,
        "rule": got.rule.name,
        "min_ratio": got.rule.min_ratio,
        "buildings": len(got.candidates),
        "areas_m2": areas[:20],
        "ratio": None if got.ratio is None or math.isinf(got.ratio) else got.ratio,
        "spread_m": got.spread_m,
        "why": got.why,
        "code": got.code,
    }


__all__ = [
    "ADDRESS_REACH_M",
    "DEFAULT",
    "MIN_RATIO",
    "READ_CAP_M",
    "SPREAD_M",
    "DwellingPick",
    "DwellingRule",
    "carrying",
    "dwelling_tie",
    "number_where",
    "ordered",
    "pick",
    "record",
    "second_read",
    "spread_m",
    "wants_dwelling",
]
