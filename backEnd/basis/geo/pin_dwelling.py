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
(``OUTBLDG``) is not filled; section 182 measured both and neither tells the buildings of one lot
apart.

**The rule** (measured in section 182, where every alternative is compared on labelled cases):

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
4. The largest carrying building must be at least :data:`MIN_RATIO` times the next largest
   (``GEO_PIN_DWELLING_CLOSE`` otherwise: a complex of like buildings, two homes on one lot).
5. It must also be the one nearest the typed street, by at least :data:`STREET_MARGIN_M`: the
   Census Bureau's road lines (TIGER) of the typed street name are read round the buildings
   (:func:`roads_near`), and each building's least distance to them is measured. No line of
   that name near (``GEO_PIN_DWELLING_NO_STREET``) or another building nearer
   (``GEO_PIN_DWELLING_STREET``: a farmstead's barn larger than the house behind it) refuses.
   Size alone named a barn or a metal shop at ratios up to 2.9 in the labelled cases; the
   street agreement refused every one of them. A wrong building is worse than a refusal.
6. The answer is stored on the check as ``dwelling``, with the rule, the areas and both
   margins. A refusal leaves the check's own refusal in place (the pin stays where the search
   put it) with this tier's reason and code beside it.
"""

from __future__ import annotations

import itertools
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import structures
from basis.geo.http import PoliteClient, SourceError

#: USA Structures gives a building an address only "within the same parcel and also within 350
#: feet of [the] address point" (Yang et al. 2024): every building carrying one address lies
#: within this of that point, so within this of the farthest carrying building read.
ADDRESS_REACH_M: Final = 107.0
#: Two buildings carrying the address farther apart than this cannot share one point within
#: :data:`ADDRESS_REACH_M` of both: they are two places carrying it.
SPREAD_M: Final = 2 * ADDRESS_REACH_M
#: The widest the second read goes (a radius, metres). It asks only for footprints whose
#: recorded address starts with the typed house number, so the answer stays a few buildings.
READ_CAP_M: Final = 400.0
#: The Census Bureau's road lines (TIGERweb): primary, secondary and local roads, each with its
#: ``NAME``. Federal work (17 U.S.C. 105); the service states "Source: U.S. Census Bureau".
ROADS_SOURCE: Final = "us-census-tigerweb-roads"
ROADS_URL: Final = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Transportation/MapServer"
)
ROAD_LAYERS: Final = (2, 6, 8)
#: How far beyond the farthest carrying building the roads are read (metres): the labelled
#: dwellings stood at most 104 m from their typed street (EVAL_REPORT 182).
ROADS_PAD_M: Final = 150.0
#: The rule section 182 chose: no wrong building on either labelled set, and the next step
#: down in ratio (1.0) named one.
RULE: Final = "largest_nearest_street"
MIN_RATIO: Final = 1.75
STREET_MARGIN_M: Final = 2.0


@dataclass(frozen=True, slots=True)
class DwellingRule:
    """The largest carrying building, when at least ``min_ratio`` times the next largest and
    nearer the typed street than any other by ``street_margin_m`` (None: the street is not
    asked, size alone decides; measured in section 182, not the default)."""

    min_ratio: float = MIN_RATIO
    street_margin_m: float | None = STREET_MARGIN_M
    name: str = RULE


DEFAULT: Final = DwellingRule()


@dataclass(frozen=True, slots=True)
class DwellingPick:
    """The building the tier names, or why none: the carrying buildings (largest first) and the
    margins the rule decided on (``ratio``: the largest's area over the next's;
    ``street_gap_m``: how much nearer the typed street the nearest building is than the next)."""

    footprint: pc.Footprint | None
    candidates: tuple[pc.Footprint, ...] = ()
    ratio: float | None = None
    spread_m: float | None = None
    street_gap_m: float | None = None
    why: str | None = None
    code: str | None = None
    rule: DwellingRule = DEFAULT


#: A road as read: its name and its polylines (lon, lat).
Road = tuple[str, tuple[tuple[tuple[float, float], ...], ...]]


def carrying(footprints: Sequence[pc.Footprint], key: str) -> list[pc.Footprint]:
    """The footprints carrying the typed address, :data:`pc.MIN_BUILDING_M2` or larger, each
    once, largest first (equal areas in a fixed order: the ring)."""
    seen = dict.fromkeys(
        f for f in footprints if f.address_key == key and f.area_m2 >= pc.MIN_BUILDING_M2
    )
    return sorted(seen, key=lambda f: (-f.area_m2, f.ring))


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


def ordered(cands: Sequence[pc.Footprint]) -> tuple[pc.Footprint, ...]:
    """Each building once, largest first (equal areas in a fixed order: the ring)."""
    return tuple(sorted(dict.fromkeys(cands), key=lambda f: (-f.area_m2, f.ring)))


def by_size(cands: Sequence[pc.Footprint], rule: DwellingRule = DEFAULT) -> DwellingPick:
    """Steps 3 and 4 of the rule (module docstring): the spread, then the size margin. A pick
    with a footprint here still needs :func:`by_street`."""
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


def typed_lines(roads: Sequence[Road], street: str) -> list[tuple[tuple[float, float], ...]]:
    """The polylines of the roads named the typed street (the check's spelling key, the
    directions left out: "N Main St" and "Main Street" are one street)."""
    want = pc.street_key(street, directions=False)
    return [
        line
        for name, lines in roads
        if name and pc.street_key(name, directions=False) == want
        for line in lines
        if len(line) >= 2
    ]


def _point_to_lines_m(at: Sequence[float], lines: Sequence[Sequence[Sequence[float]]]) -> float:
    best = math.inf
    for line in lines:
        local = [pc._local(p, at) for p in line]
        for (ax, ay), (bx, by) in itertools.pairwise(local):
            dx, dy = bx - ax, by - ay
            length = dx * dx + dy * dy
            t = 0.0 if length == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / length))
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def street_distance_m(
    ring: Sequence[Sequence[float]], lines: Sequence[Sequence[Sequence[float]]]
) -> float:
    """Ground metres between a footprint and the nearest of the lines: the least of each
    corner's distance to the lines and each line vertex's distance to the outline (two
    segments come closest at an end of one of them)."""
    best = min((_point_to_lines_m(p, lines) for p in ring), default=math.inf)
    outline = [(float(p[0]), float(p[1])) for p in ring]
    for line in lines:
        for p in line:
            best = min(best, pc.outline_distance_m(p, outline))
    return best


def by_street(
    got: DwellingPick, lines: Sequence[Sequence[Sequence[float]]], rule: DwellingRule = DEFAULT
) -> DwellingPick:
    """Step 5: the size pick stands only if it is also the building nearest the typed street,
    by at least ``rule.street_margin_m``."""
    if got.footprint is None or rule.street_margin_m is None:
        return got
    if not lines:
        return replace(
            got,
            footprint=None,
            why="no street of the typed name was found near the buildings carrying the "
            "address, so the largest could not be checked against it",
            code=E.GEO_PIN_DWELLING_NO_STREET,
        )
    dist = sorted((street_distance_m(f.ring, lines), i) for i, f in enumerate(got.candidates))
    gap = round(dist[1][0] - dist[0][0], 1)
    nearest = got.candidates[dist[0][1]]
    if nearest != got.footprint or gap < rule.street_margin_m:
        return replace(
            got,
            footprint=None,
            street_gap_m=gap,
            why=f"the largest building carrying the typed address ({got.footprint.area_m2:.0f} "
            "m2) is not clearly the one nearest the typed street "
            f"(the nearest is {nearest.area_m2:.0f} m2, {gap:.1f} m nearer than the next)",
            code=E.GEO_PIN_DWELLING_STREET,
        )
    return replace(got, street_gap_m=gap)


async def roads_near(client: PoliteClient, at: tuple[float, float], radius_m: float) -> list[Road]:
    """The Census Bureau's road lines within ``radius_m`` of ``at`` (:data:`ROAD_LAYERS`), each
    with its name. Raises :class:`SourceError` when a layer does not answer usably."""
    out: list[Road] = []
    for layer in ROAD_LAYERS:
        url = f"{ROADS_URL}/{layer}/query"
        answer = (
            await client.get(
                url,
                {
                    "geometry": f"{at[0]},{at[1]}",
                    "geometryType": "esriGeometryPoint",
                    "inSR": "4326",
                    "spatialRel": "esriSpatialRelIntersects",
                    "distance": str(radius_m),
                    "units": "esriSRUnit_Meter",
                    "outFields": "NAME",
                    "returnGeometry": "true",
                    "outSR": "4326",
                    "f": "geojson",
                },
            )
        ).json()
        features = answer.get("features") if isinstance(answer, dict) else None
        if not isinstance(answer, dict) or "error" in answer or not isinstance(features, list):
            raise SourceError(
                E.GEO_SOURCE_BAD_RESPONSE,
                f"the road query failed: {str(answer)[:200]}",
                url=url,
            )
        for f in features:
            if not isinstance(f, dict):
                continue
            name = str((f.get("properties") or {}).get("NAME") or "")
            geometry = f.get("geometry") or {}
            coords = geometry.get("coordinates") or []
            kind = geometry.get("type")
            parts = {"LineString": [coords], "MultiLineString": coords}.get(str(kind), [])
            lines = tuple(
                tuple((float(p[0]), float(p[1])) for p in part)
                for part in parts
                if isinstance(part, list)
            )
            if name and lines:
                out.append((name, lines))
    return out


def roads_read(cands: Sequence[pc.Footprint]) -> tuple[tuple[float, float], float]:
    """Where and how far the roads are read: round the carrying buildings' box centre, out to
    :data:`ROADS_PAD_M` beyond the farthest corner (at most :data:`READ_CAP_M`)."""
    centre = _centre(cands)
    reach = max(pc.ground_m(centre, p) for f in cands for p in f.ring)
    return centre, min(reach + ROADS_PAD_M, READ_CAP_M)


def pick(
    cands: Sequence[pc.Footprint],
    lines: Sequence[Sequence[Sequence[float]]],
    rule: DwellingRule = DEFAULT,
) -> DwellingPick:
    """The whole rule on the carrying buildings and the typed street's lines."""
    return by_street(by_size(cands, rule), lines, rule)


async def dwelling_tie(
    client: PoliteClient,
    key: str,
    number: str,
    street: str,
    footprints: Sequence[pc.Footprint],
    outcomes: list[dict[str, Any]],
    rule: DwellingRule = DEFAULT,
) -> tuple[DwellingPick, list[pc.Footprint]]:
    """The dwelling among the footprints carrying ``key`` (module docstring): the second read
    (footprints recording the typed house ``number``, :func:`second_read`), the size step, then
    the roads (read only when the size step named a building) and the street step. Returns the
    pick and the footprints with the second read merged in. A read that fails is recorded in
    ``outcomes`` and refuses (``GEO_PIN_DWELLING_UNREAD``): an incomplete set could miss the
    largest, and no street read cannot confirm it."""
    cands = carrying(footprints, key)

    def unread(what: str) -> DwellingPick:
        return DwellingPick(
            None,
            ordered(cands),
            why=f"the {what} round the buildings carrying the address could not be read",
            code=E.GEO_PIN_DWELLING_UNREAD,
            rule=rule,
        )

    centre, radius = second_read(cands)
    where = number_where(number)
    started = time.monotonic()
    try:
        if where is None:
            raise SourceError(E.GEO_SOURCE_BAD_RESPONSE, "the house number cannot be queried")
        more = await pc.footprints_near(client, centre, radius, where=where)
    except SourceError as exc:
        outcomes.append(pc._outcome(structures.SOURCE, started, "failed", exc.code))
        return unread("footprints"), list(footprints)
    outcomes.append(pc._outcome(structures.SOURCE, started, "ok" if more else "none"))
    merged = pc.merge_footprints(footprints, more)
    cands = carrying(merged, key)
    sized = by_size(cands, rule)
    if sized.footprint is None or rule.street_margin_m is None:
        return sized, merged
    at, reach = roads_read(sized.candidates)
    started = time.monotonic()
    try:
        roads = await roads_near(client, at, reach)
    except SourceError as exc:
        outcomes.append(pc._outcome(ROADS_SOURCE, started, "failed", exc.code))
        return replace(unread("streets"), ratio=sized.ratio, spread_m=sized.spread_m), merged
    outcomes.append(pc._outcome(ROADS_SOURCE, started, "ok" if roads else "none"))
    return by_street(sized, typed_lines(roads, street), rule), merged


def record(got: DwellingPick) -> dict[str, Any]:
    """The tier's answer as stored on the check (``placement_check.dwelling``)."""
    areas = [round(f.area_m2, 1) for f in got.candidates]
    return {
        "tied": got.footprint is not None,
        "rule": got.rule.name,
        "min_ratio": got.rule.min_ratio,
        "street_margin_m": got.rule.street_margin_m,
        "buildings": len(got.candidates),
        "areas_m2": areas[:20],
        "ratio": None if got.ratio is None or math.isinf(got.ratio) else got.ratio,
        "spread_m": got.spread_m,
        "street_gap_m": got.street_gap_m,
        "why": got.why,
        "code": got.code,
    }


__all__ = [
    "ADDRESS_REACH_M",
    "DEFAULT",
    "MIN_RATIO",
    "READ_CAP_M",
    "ROADS_SOURCE",
    "SPREAD_M",
    "STREET_MARGIN_M",
    "DwellingPick",
    "DwellingRule",
    "by_size",
    "by_street",
    "carrying",
    "dwelling_tie",
    "number_where",
    "pick",
    "record",
    "roads_near",
    "second_read",
    "spread_m",
    "street_distance_m",
    "typed_lines",
    "wants_dwelling",
]
