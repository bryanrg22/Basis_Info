"""Tie a typed address to one building (EVAL_REPORT 140).

The pin the capture's search places for a typed address is where the search engine puts that
address, not necessarily on the building: a street-range geocoder puts it on the street, a
parcel geocoder on the lot's centre, a farm's label point can sit a hundred metres from the
house. The lidar shell measures "the building at the pin" (the one under it, else the nearest
within 15 m), so a pin off the building measures a neighbour's roof or nothing.

This module holds the address side of that check: how two spellings of one address are
compared (:func:`address_key`, after USPS Publication 28's standard abbreviations) and the
address point the USDOT National Address Database (NAD) holds for a typed number and street
near a first pin (:func:`address_point`). NAD cannot be searched by street name alone (such a
query runs for about a minute and fails), so it is asked within :data:`NAD_RADIUS_M` of the
first pin for the typed house number, and the street is compared here.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from basis.errors.codes import E
from basis.geo import registry, structures
from basis.geo.geometry import ellipsoid_area_m2
from basis.geo.http import PoliteClient, SourceError

NAD_URL: Final = (
    "https://services.arcgis.com/xOi1kZaI0eWDREZv/ArcGIS/rest/services/"
    "Address_Points_from_National_Address_Database_view/FeatureServer/0/query"
)
NAD_SOURCE: Final = "us-nad-address-points"  # its entry in sources.json holds the terms
#: How far from the first pin NAD is asked for the typed number. A street-range pin lies a
#: median 59 m and at worst about 2.9 km (rural, 95th percentile) from the house in the
#: published comparisons; section 140 measured what this radius finds.
NAD_RADIUS_M: Final = 1000.0
#: Address points of one address this close together are one place (a building's unit records
#: are often stacked on one spot or spread over its roof).
SAME_PLACE_M: Final = 30.0

#: USPS Publication 28, Appendix C1 (street suffixes; the common ones) and the directionals.
SUFFIXES: Final[dict[str, str]] = {
    "ALLEY": "ALY", "AVENUE": "AVE", "AV": "AVE", "AVN": "AVE", "BOULEVARD": "BLVD",
    "BOUL": "BLVD", "BEND": "BND", "BLUFF": "BLF", "BRANCH": "BR", "BRIDGE": "BRG",
    "BROOK": "BRK", "BYPASS": "BYP", "CAUSEWAY": "CSWY", "CENTER": "CTR", "CIRCLE": "CIR",
    "CIRC": "CIR", "CLIFF": "CLF", "CLUB": "CLB", "COMMON": "CMN", "CORNER": "COR",
    "COURSE": "CRSE", "COURT": "CT", "COURTS": "CTS", "COVE": "CV", "CREEK": "CRK",
    "CRESCENT": "CRES", "CREST": "CRST", "CROSSING": "XING", "DALE": "DL", "DRIVE": "DR",
    "DRV": "DR", "ESTATE": "EST", "ESTATES": "ESTS", "EXPRESSWAY": "EXPY", "EXTENSION": "EXT",
    "FALLS": "FLS", "FERRY": "FRY", "FIELD": "FLD", "FIELDS": "FLDS", "FLAT": "FLT",
    "FOREST": "FRST", "FORK": "FRK", "FREEWAY": "FWY", "GARDEN": "GDN", "GARDENS": "GDNS",
    "GATEWAY": "GTWY", "GLEN": "GLN", "GREEN": "GRN", "GROVE": "GRV", "HARBOR": "HBR",
    "HAVEN": "HVN", "HEIGHTS": "HTS", "HIGHWAY": "HWY", "HILL": "HL", "HILLS": "HLS",
    "HOLLOW": "HOLW", "ISLAND": "IS", "JUNCTION": "JCT", "KNOLL": "KNL", "LAKE": "LK",
    "LAKES": "LKS", "LANDING": "LNDG", "LANE": "LN", "LOOP": "LOOP", "MANOR": "MNR",
    "MEADOW": "MDW", "MEADOWS": "MDWS", "MILL": "ML", "MOUNT": "MT", "MOUNTAIN": "MTN",
    "ORCHARD": "ORCH", "OVAL": "OVAL", "PARK": "PARK", "PARKWAY": "PKWY", "PKY": "PKWY",
    "PASS": "PASS", "PATH": "PATH", "PIKE": "PIKE", "PINES": "PNES", "PLACE": "PL",
    "PLAIN": "PLN", "PLAINS": "PLNS", "PLAZA": "PLZ", "POINT": "PT", "POINTE": "PT",
    "PORT": "PRT", "PRAIRIE": "PR", "RANCH": "RNCH", "RIDGE": "RDG", "RIVER": "RIV",
    "ROAD": "RD", "ROUTE": "RTE", "ROW": "ROW", "RUN": "RUN", "SHORE": "SHR",
    "SHORES": "SHRS", "SPRING": "SPG", "SPRINGS": "SPGS", "SQUARE": "SQ", "STATION": "STA",
    "STREAM": "STRM", "STREET": "ST", "STR": "ST", "SUMMIT": "SMT", "TERRACE": "TER",
    "TRACE": "TRCE", "TRACK": "TRAK", "TRAIL": "TRL", "TURNPIKE": "TPKE", "UNION": "UN",
    "VALLEY": "VLY", "VIEW": "VW", "VILLAGE": "VLG", "VISTA": "VIS", "WALK": "WALK",
    "WAY": "WAY", "WELLS": "WLS", "WOODS": "WDS",
}  # fmt: skip
DIRECTIONS: Final[dict[str, str]] = {
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHEAST": "NE",
    "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW", "N": "N", "S": "S", "E": "E",
    "W": "W", "NE": "NE", "NW": "NW", "SE": "SE", "SW": "SW",
}  # fmt: skip
ORDINALS: Final[dict[str, str]] = {
    "FIRST": "1ST", "SECOND": "2ND", "THIRD": "3RD", "FOURTH": "4TH", "FIFTH": "5TH",
    "SIXTH": "6TH", "SEVENTH": "7TH", "EIGHTH": "8TH", "NINTH": "9TH", "TENTH": "10TH",
}  # fmt: skip
_UNIT: Final = re.compile(
    r"\s*(?:,\s*)?(?:#|\b(?:APT|APARTMENT|UNIT|STE|SUITE|BLDG|LOT|TRLR|RM|FL)\b\.?)\s*[A-Z0-9-]+\s*$"
)
_NUMBER: Final = re.compile(r"^\s*(\d+[A-Z]?(?:[-/]\d+[A-Z]?)?)\s+(.+?)\s*$")


def _tokens(text: str) -> list[str]:
    return [t for t in re.sub(r"[^A-Z0-9 ]+", " ", text.upper()).split() if t]


def street_key(street: str, *, directions: bool = True) -> str:
    """A street name in one spelling: upper case, punctuation dropped, the suffix, the
    directionals and the ordinal words in USPS's abbreviations; without ``directions`` the
    directionals are dropped (East and West Lakeview Road then compare equal)."""
    tokens = _route_names(_tokens(_UNIT.sub("", street.upper())))
    ends = {0, len(tokens) - 1}
    core = [t for i, t in enumerate(tokens) if not (i in ends and t in DIRECTIONS)]
    # "North Avenue", "East Street": the direction is the name, not a prefix.
    named = len(core) == 0 or (len(core) == 1 and core[0] in _SUFFIX_FORMS)
    out: list[str] = []
    for i, t in enumerate(tokens):
        if not named and t in DIRECTIONS and i in ends and len(tokens) > 1:
            if directions:
                out.append(DIRECTIONS[t])
            continue
        if i == len(tokens) - 1 and i > 0 and t in SUFFIXES:
            out.append(SUFFIXES[t])
            continue
        if i > 0 and i == len(tokens) - 2 and t in SUFFIXES and tokens[-1] in DIRECTIONS:
            out.append(SUFFIXES[t])
            continue
        if named and t in DIRECTIONS:
            out.append(DIRECTIONS[t])
            continue
        out.append(ORDINALS.get(t, t))
    return " ".join(out)


_SUFFIX_FORMS: Final = frozenset(SUFFIXES) | frozenset(SUFFIXES.values())
#: Route names written several ways: "Highway 12" / "Hwy 12", "County Road 5" / "CR 5",
#: "St Mary" / "Saint Mary" (a leading "St" before a name is Saint).
_ROUTES: Final[dict[tuple[str, ...], tuple[str, ...]]] = {
    ("COUNTY", "ROAD"): ("CR",), ("CO", "RD"): ("CR",), ("COUNTY", "RD"): ("CR",),
    ("STATE", "ROUTE"): ("SR",), ("STATE", "RTE"): ("SR",), ("STATE", "HIGHWAY"): ("SH",),
    ("STATE", "HWY"): ("SH",), ("FARM", "TO", "MARKET"): ("FM",),
}  # fmt: skip


def _route_names(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i = 0
    while i < len(tokens):
        for words, short in _ROUTES.items():
            if tuple(tokens[i : i + len(words)]) == words and i + len(words) < len(tokens):
                out.extend(short)
                i += len(words)
                break
        else:
            t = tokens[i]
            if t in ("HIGHWAY", "ROUTE") and i + 1 < len(tokens):
                t = SUFFIXES[t]
            elif t == "ST" and i == 0 and len(tokens) > 2:
                t = "SAINT"
            elif t == "MT" and i == 0 and len(tokens) > 2:
                t = "MOUNT"
            out.append(t)
            i += 1
    return out


def number_key(number: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", number.upper())


def address_key(number: str, street: str, *, directions: bool = True) -> str:
    """The comparable form of a house number and street: ``"805|EXAMPLE DR"``."""
    return f"{number_key(number)}|{street_key(street, directions=directions)}"


def split_line(line: str) -> tuple[str, str] | None:
    """The house number and street of a typed or recorded address line (the part before the
    first comma; a unit at its end is dropped), or ``None`` when it does not start with a
    number (a post office box, a rural route box, a place name)."""
    head = line.split(",")[0].strip()
    head = _UNIT.sub("", head.upper())
    if re.match(r"^\s*(P\.?\s*O\.?\s*BOX|BOX|RR|R\.R\.|RURAL ROUTE|HC|STAR ROUTE)\b", head):
        return None
    found = _NUMBER.match(head)
    if found is None:
        return None
    return found[1], found[2]


def has_unit(line: str) -> bool:
    head = line.split(",")[0]
    return _UNIT.search(head.upper()) is not None


def ground_m(a: Sequence[float], b: Sequence[float]) -> float:
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    east = math.radians(b[0] - a[0]) * 6_371_008.8 * k
    north = math.radians(b[1] - a[1]) * 6_371_008.8
    return math.hypot(east, north)


@dataclass(frozen=True, slots=True)
class AddressPoint:
    """The address point found, or why none: ``point`` is ``(lon, lat)``."""

    point: tuple[float, float] | None
    why: str | None = None
    code: str | None = None
    placement: str | None = None
    candidates: int = 0
    direction_dropped: bool = False
    records: tuple[Mapping[str, Any], ...] = field(default=())
    spelling_close: bool = False


#: The shortest street name (in its one spelling, without directions) a typing slip is
#: forgiven in: a one-letter change in a short name is another name (OAK ST, OAT ST).
CLOSE_SPELLING_MIN: Final = 8


def one_edit_apart(a: str, b: str) -> bool:
    """Whether two strings differ by exactly one letter changed, added, dropped, or two
    neighbouring letters swapped (optimal string alignment distance 1)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return (
            len(diff) == 2
            and diff[1] == diff[0] + 1
            and a[diff[0]] == b[diff[1]]
            and a[diff[1]] == b[diff[0]]
        )
    short, long = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1 :]


def pick_address_point(
    features: Sequence[Mapping[str, Any]], number: str, street: str
) -> AddressPoint:
    """The one place among NAD features (GeoJSON, NAD's fields) that carries the typed number
    and street. The street is compared with the directionals first; when none matches, without
    them; when none matches either, one typing slip away (:func:`one_edit_apart`, names of
    :data:`CLOSE_SPELLING_MIN` letters or more); and then only a single place is accepted (a
    street with East and West halves has two: refused). Unit records are one place with their
    building when within :data:`SAME_PLACE_M`."""
    exact = address_key(number, street)
    loose = address_key(number, street, directions=False)
    loose_street = street_key(street, directions=False)
    # Each record with its tier: 0 the street as typed, 1 without directions, 2 one slip away.
    records: list[tuple[tuple[float, float], Mapping[str, Any], int]] = []
    for f in features:
        props = f.get("properties") or {}
        geometry = f.get("geometry") or {}
        coords = geometry.get("coordinates")
        if not isinstance(coords, list) or len(coords) < 2:
            continue
        n = str(props.get("AddNo_Full") or props.get("Add_Number") or "")
        s = str(props.get("StNam_Full") or "")
        if not n or not s:
            continue
        at = (float(coords[0]), float(coords[1]))
        if address_key(n, s) == exact:
            records.append((at, props, 0))
        elif address_key(n, s, directions=False) == loose:
            records.append((at, props, 1))
        elif (
            number_key(n) == number_key(number)
            and len(loose_street) >= CLOSE_SPELLING_MIN
            and one_edit_apart(street_key(s, directions=False), loose_street)
        ):
            records.append((at, props, 2))
    if not records:
        return AddressPoint(
            None,
            "no address point carries this number and street nearby",
            E.GEO_PIN_NO_ADDRESS_POINT,
        )
    tier = min(r[2] for r in records)
    matched = [r for r in records if r[2] == tier]
    dropped = tier == 1
    close = tier == 2
    # Group into places: a record joins the first place within SAME_PLACE_M.
    places: list[list[tuple[tuple[float, float], Mapping[str, Any], int]]] = []
    for r in matched:
        for place in places:
            if ground_m(place[0][0], r[0]) <= SAME_PLACE_M:
                place.append(r)
                break
        else:
            places.append([r])
    if len(places) > 1:
        return AddressPoint(
            None,
            f"{len(places)} places carry this number and street "
            + (
                "(the direction typed matches none)"
                if dropped
                else "(each one letter from the spelling typed)"
                if close
                else "nearby"
            ),
            E.GEO_PIN_AMBIGUOUS,
            candidates=len(places),
            direction_dropped=dropped,
            spelling_close=close,
        )
    place = places[0]
    whole = [r for r in place if not str(r[1].get("Unit") or "").strip()] or place
    lon = sum(r[0][0] for r in whole) / len(whole)
    lat = sum(r[0][1] for r in whole) / len(whole)
    return AddressPoint(
        (lon, lat),
        placement=str(whole[0][1].get("Placement") or "") or None,
        candidates=1,
        direction_dropped=dropped,
        records=tuple(r[1] for r in whole),
        spelling_close=close,
    )


def number_where(number: str) -> str | None:
    """The address-point query's number clause. A hyphenated number (Queens' "101-34") is
    stored with its first part as a prefix and ``Add_Number`` 34, so every run of digits is
    asked for; the full number then picks the record (EVAL_REPORT 140.5). ``None`` when the
    number has no digits."""
    runs = sorted({int(d) for d in re.findall(r"\d+", number)})
    if not runs:
        return None
    return (
        f"Add_Number = {runs[0]}"
        if len(runs) == 1
        else f"Add_Number IN ({', '.join(map(str, runs))})"
    )


async def address_point(
    client: PoliteClient,
    number: str,
    street: str,
    near: tuple[float, float],
    *,
    radius_m: float = NAD_RADIUS_M,
) -> AddressPoint:
    """NAD's point for ``number street`` within ``radius_m`` of ``near`` (lon, lat). Raises
    :class:`SourceError` when the service does not answer usably."""
    where = number_where(number)
    if where is None:
        return AddressPoint(None, "the address has no house number", E.GEO_PIN_NO_ADDRESS_POINT)
    params: dict[str, str | int | float] = {
        "where": where,
        "geometry": f"{near[0]},{near[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": "AddNo_Full,Add_Number,StNam_Full,Unit,Placement,Zip_Code,State",
        "outSR": "4326",
        "f": "geojson",
    }
    answer = (await client.get(NAD_URL, params)).json()
    if not isinstance(answer, dict) or "error" in answer:
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            f"the address points query failed: {str(answer)[:200]}",
            url=NAD_URL,
        )
    features = answer.get("features")
    if not isinstance(features, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            "the address points layer answered without features",
            url=NAD_URL,
        )
    return pick_address_point([f for f in features if isinstance(f, dict)], number, street)


# ------------------------------------------------------------------ the building at a point

#: Smaller footprints are sheds and slivers, not the building a study is about (USA
#: Structures' own floor is 450 SF, 42 m2; a one-car garage is about 25 m2).
MIN_BUILDING_M2: Final = 40.0


@dataclass(frozen=True, slots=True)
class Footprint:
    """A building footprint on record: its outer ring (lon, lat, open), area and, where the
    record carries one, the address key of the address attached to it."""

    ring: tuple[tuple[float, float], ...]
    area_m2: float
    address_key: str | None = None
    occupancy_class: str | None = None


@dataclass(frozen=True, slots=True)
class BuildingPick:
    """The footprint picked for a point, or why none: ``distance_m`` from the point to its
    outline (0 inside), ``runner_up_m`` the next footprint's (``None`` when there is none)."""

    footprint: Footprint | None
    distance_m: float | None = None
    runner_up_m: float | None = None
    why: str | None = None
    code: str | None = None


def _local(p: Sequence[float], origin: Sequence[float]) -> tuple[float, float]:
    k = math.cos(math.radians(origin[1]))
    return (
        math.radians(p[0] - origin[0]) * 6_371_008.8 * k,
        math.radians(p[1] - origin[1]) * 6_371_008.8,
    )


def inside(at: Sequence[float], ring: Sequence[Sequence[float]]) -> bool:
    x, y = at[0], at[1]
    hit = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def outline_distance_m(at: Sequence[float], ring: Sequence[Sequence[float]]) -> float:
    """Ground metres from ``at`` to the ring's outline; 0 inside."""
    if inside(at, ring):
        return 0.0
    local = [_local(p, at) for p in ring]
    best = math.inf
    for (ax, ay), (bx, by) in zip(local, [*local[1:], local[0]], strict=True):
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = 0.0 if length == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / length))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def pick_building(
    footprints: Sequence[Footprint],
    at: Sequence[float],
    *,
    radius_m: float,
    margin_m: float,
    min_area_m2: float = MIN_BUILDING_M2,
) -> BuildingPick:
    """The footprint a point names: the one that holds it (the smallest, where footprints
    overlap); else the one whose outline is nearest within ``radius_m``, unless another lies
    within ``margin_m`` farther (then the point names no single building: refused). Footprints
    under ``min_area_m2`` are not buildings here."""
    measured = sorted(
        (
            (outline_distance_m(at, f.ring), f.area_m2, f)
            for f in footprints
            if f.area_m2 >= min_area_m2 and len(f.ring) >= 3
        ),
        key=lambda item: (item[0], item[1]),
    )
    if not measured:
        return BuildingPick(
            None, why="no building footprint on record near the point", code=E.GEO_PIN_OFF_BUILDING
        )
    holding = [m for m in measured if m[0] == 0.0]
    if holding:
        d, _, f = holding[0]
        rest = [m for m in measured if m[0] > 0.0]
        return BuildingPick(f, 0.0, rest[0][0] if rest else None)
    d, _, f = measured[0]
    runner = measured[1][0] if len(measured) > 1 else None
    if d > radius_m:
        return BuildingPick(
            None,
            d,
            runner,
            why=f"the nearest building is {d:.0f} m from the point (more than {radius_m:g} m)",
            code=E.GEO_PIN_OFF_BUILDING,
        )
    if runner is not None and runner - d < margin_m:
        return BuildingPick(
            None,
            d,
            runner,
            why=f"two buildings are {d:.0f} and {runner:.0f} m from the point",
            code=E.GEO_PIN_AMBIGUOUS,
        )
    return BuildingPick(f, d, runner)


def interior_point(ring: Sequence[Sequence[float]]) -> tuple[float, float]:
    """A point inside the ring: its area centroid when inside, else the nearest of a 25 x 25
    grid over its box that is (deterministic; the measuring tests' pin rule)."""
    pts = [(float(p[0]), float(p[1])) for p in ring]
    ox, oy = pts[0]
    k = math.cos(math.radians(sum(p[1] for p in pts) / len(pts)))
    local = [((x - ox) * k, y - oy) for x, y in pts]
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(local, [*local[1:], local[0]], strict=True):
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if a != 0:
        c = (ox + cx / (3 * a) / k, oy + cy / (3 * a))
        if inside(c, pts):
            return c
    else:
        c = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    best: tuple[float, tuple[float, float]] | None = None
    for i in range(25):
        for j in range(25):
            q = (
                min(xs) + (i + 0.5) / 25 * (max(xs) - min(xs)),
                min(ys) + (j + 0.5) / 25 * (max(ys) - min(ys)),
            )
            if inside(q, pts):
                d = math.hypot(q[0] - c[0], q[1] - c[1])
                if best is None or d < best[0]:
                    best = (d, q)
    if best is None:
        raise ValueError("no point inside the ring")
    return best[1]


# ------------------------------------------------------------------ the decision

#: The footprint fields asked for: occupancy, and the address the layer carries.
FOOTPRINT_FIELDS: Final = "OCC_CLS,PROP_ADDR"
#: How far round the search's pin the footprints are asked for.
NEAR_M: Final = 100.0
#: The address point is on its building or within this of it (NAD's "Site" points sit on the
#: lot; section 140 measured how far).
POINT_RADIUS_M: Final = 10.0
POINT_MARGIN_M: Final = 3.0
#: With nothing on record for the address, the building the pin is on (or, with a radius, the
#: nearest within it) is only a guess. Section 140.4 measured it from street-range pins on the
#: 124 labelled houses: by position alone it named the house 0 times and another building 2
#: times inside a building, 0 and 5 within 10 m. So the product refuses rather than guesses
#: (``PIN_DECIDES`` false): the pin stays where the search put it and the engineer places it.
PIN_DECIDES: Final = False
PIN_RADIUS_M: Final = 0.0
PIN_MARGIN_M: Final = 3.0


@dataclass(frozen=True, slots=True)
class Decision:
    """Which building the typed address names, and how that was found.

    ``status``: ``on_building`` (the search's pin is on the building tied to the address, or on
    a building and nothing contradicts it), ``moved`` (the address ties to a building the pin
    is not on: the point to use is on it), ``refused`` (no single building; the pin stays).
    ``by``: ``address_point``, ``recorded_address``, ``parcel``, ``dwelling`` or ``pin``."""

    status: str
    by: str | None
    footprint: Footprint | None
    point: tuple[float, float] | None
    moved_m: float | None
    why: str | None = None
    code: str | None = None
    disagreement: str | None = None


def decide(
    pin: tuple[float, float],
    footprints: Sequence[Footprint],
    key: str | None,
    address: AddressPoint | None,
    *,
    radius_m: float,
    margin_m: float,
    use_address_point: bool = True,
    use_recorded_address: bool = True,
    use_pin: bool = True,
    point_radius_m: float = POINT_RADIUS_M,
    point_margin_m: float = POINT_MARGIN_M,
) -> Decision:
    """The building a typed address names near the search's pin.

    In order: the building holding the address point for the typed number and street (NAD);
    else the one footprint near the pin whose recorded address is the typed one; else the
    building at the pin (:func:`pick_building` with ``radius_m`` and ``margin_m``). When a
    record ties the address to one building and the pin sits on another, the record wins and
    the pin's building is kept as ``disagreement``. With ``use_pin`` false nothing but a
    record ties a building: a pin on a building no record names is refused
    (``GEO_PIN_NO_ADDRESS_POINT``)."""
    at_pin = pick_building(footprints, pin, radius_m=radius_m, margin_m=margin_m)
    tied: tuple[str, Footprint] | None = None
    hits: list[Footprint] = []
    if use_address_point and address is not None and address.point is not None:
        by_point = pick_building(
            footprints, address.point, radius_m=point_radius_m, margin_m=point_margin_m
        )
        if by_point.footprint is not None:
            tied = ("address_point", by_point.footprint)
    if tied is None and use_recorded_address and key is not None:
        hits = [f for f in footprints if f.address_key == key and f.area_m2 >= MIN_BUILDING_M2]
        if len(hits) == 1:
            tied = ("recorded_address", hits[0])
    if tied is not None:
        by, footprint = tied
        on_it = inside(pin, footprint.ring)
        disagreement = None
        if (
            at_pin.footprint is not None
            and at_pin.distance_m == 0.0
            and at_pin.footprint.ring != footprint.ring
        ):
            disagreement = "the search's pin is on another building"
        if on_it:
            return Decision("on_building", by, footprint, pin, 0.0)
        point = interior_point(footprint.ring)
        return Decision(
            "moved",
            by,
            footprint,
            point,
            round(ground_m(pin, point), 1),
            disagreement=disagreement,
        )
    # Several footprints recording the typed address are records that disagree, not a record
    # missing: say so (the code is unchanged; EVAL_REPORT 177 found the old wording at fl1).
    several = (
        f"{len(hits)} buildings on record carry the typed address and nothing says which"
        if len(hits) >= 2
        else None
    )
    if at_pin.footprint is None:
        return Decision("refused", None, None, None, None, several or at_pin.why, at_pin.code)
    if not use_pin:
        return Decision(
            "refused",
            None,
            None,
            None,
            None,
            several or "nothing on record ties the typed address to a building near the point",
            E.GEO_PIN_NO_ADDRESS_POINT,
        )
    if at_pin.distance_m == 0.0:
        return Decision("on_building", "pin", at_pin.footprint, pin, 0.0)
    point = interior_point(at_pin.footprint.ring)
    return Decision("moved", "pin", at_pin.footprint, point, round(ground_m(pin, point), 1))


# ------------------------------------------------------------------ the check, end to end


def footprint_key(recorded: object) -> str | None:
    """The comparable form of a footprint's recorded address (``PROP_ADDR``), or ``None``."""
    parts = split_line(str(recorded or ""))
    return None if parts is None else address_key(*parts)


def footprints_from(features: Sequence[Mapping[str, Any]]) -> list[Footprint]:
    out: list[Footprint] = []
    for feature in features:
        props = feature.get("properties") or {}
        for ring in structures.outer_rings(feature.get("geometry")):
            out.append(
                Footprint(
                    tuple(ring),
                    ellipsoid_area_m2([ring]),
                    footprint_key(props.get("PROP_ADDR")),
                    props.get("OCC_CLS"),
                )
            )
    return out


def merge_footprints(*reads: Sequence[Footprint]) -> list[Footprint]:
    """The footprints of several reads, each once. Two reads round nearby points return the
    same footprints, and a building listed twice is "another building as near" to the pick,
    so the address point's own building would be refused as ambiguous (EVAL_REPORT 140.5)."""
    return list(dict.fromkeys(f for read in reads for f in read))


async def footprints_near(
    client: PoliteClient,
    at: tuple[float, float],
    radius_m: float = NEAR_M,
    *,
    where: str | None = None,
) -> list[Footprint]:
    """USA Structures footprints within ``radius_m`` of ``at`` (and matching ``where``, an
    attribute clause, when given). Raises :class:`SourceError` when the service does not answer
    usably."""
    params: dict[str, str | int | float] = {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": FOOTPRINT_FIELDS,
        "outSR": "4326",
        "f": "geojson",
    }
    if where is not None:
        params["where"] = where
    answer = (await client.get(structures.URL, params)).json()
    features = answer.get("features") if isinstance(answer, dict) else None
    if not isinstance(answer, dict) or "error" in answer or not isinstance(features, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            f"the footprint query failed: {str(answer)[:200]}",
            url=structures.URL,
        )
    return footprints_from([f for f in features if isinstance(f, dict)])


def _outcome(source: str, started: float, status: str, code: str | None = None) -> dict[str, Any]:
    return {
        "source": source,
        "status": status,
        "code": code,
        "seconds": round(time.monotonic() - started, 2),
    }


async def check_pin(
    client: PoliteClient,
    address: str | None,
    pin: tuple[float, float],
    *,
    radius_m: float,
    margin_m: float,
    use_address_point: bool = True,
    use_pin: bool = True,
    parcels: Sequence[registry.Source] | None = None,
    geocoder: Callable[[str], Awaitable[Any]] | None = None,
    dwelling: Any = None,
) -> dict[str, Any]:
    """Which building the typed ``address`` names near the search's ``pin`` (lon, lat): the
    record stored on the pin as ``check`` (docs/api/PROPERTY_CAPTURE.md, EVAL_REPORT 140).

    ``status``: ``on_building`` / ``moved`` / ``refused`` (:class:`Decision`), or
    ``unchecked`` when the footprints could not be read (the source's failure is in
    ``sources``). A failing address-point service is recorded and the check goes on without
    it. Nothing here is guessed: a pin that cannot be tied to one building is refused with the
    reason, and the pin stays where the search put it.

    ``parcels`` (``CAPTURE_PIN_PARCEL``, EVAL_REPORT 174; None: off): the parcel layers the
    third tier may ask when the two records refused for want of a record
    (:mod:`basis.geo.pin_parcel`); its answer is stored as ``parcel``.

    ``geocoder`` (``CAPTURE_PIN_GEOCODER``, EVAL_REPORT 177; None: off): a second source's point
    for the typed line (:mod:`basis.geo.pin_geocode`), asked on the same refusals before the
    parcel tier; the records round its point decide, never the point itself. Its answer is
    stored as ``geocoder``; with the parcel tier on too, the lots round its point are asked
    when those round the search's point tie nothing.

    ``dwelling`` (``CAPTURE_PIN_DWELLING``, EVAL_REPORT 182; None: off): a
    :class:`basis.geo.pin_dwelling.DwellingRule`, asked only where the check refused because
    several footprints carry the typed address (:mod:`basis.geo.pin_dwelling`); its answer is
    stored as ``dwelling``, and a building it names is ``by: dwelling``. Its refusals and the
    other tiers' never meet: those are asked only where fewer than two footprints carry it."""
    sources: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        footprints = await footprints_near(client, pin)
    except SourceError as exc:
        sources.append(_outcome(structures.SOURCE, started, "failed", exc.code))
        return {
            "status": "unchecked",
            "by": None,
            "searched": list(pin),
            "point": None,
            "moved_m": None,
            "building": None,
            "address_point": None,
            "why": "the building footprints could not be read",
            "code": E.GEO_PIN_UNCHECKED,
            "disagreement": None,
            "sources": sources,
        }
    sources.append(_outcome(structures.SOURCE, started, "ok" if footprints else "none"))
    parts = None if address is None else split_line(address)
    key = None if parts is None else address_key(*parts)
    found: AddressPoint | None = None
    if use_address_point and parts is not None:
        started = time.monotonic()
        try:
            found = await address_point(client, parts[0], parts[1], pin)
        except SourceError as exc:
            sources.append(_outcome(NAD_SOURCE, started, "failed", exc.code))
        else:
            sources.append(
                _outcome(NAD_SOURCE, started, "ok" if found.point else "none", found.code)
            )
            if found.point is not None and ground_m(pin, found.point) > NEAR_M - POINT_RADIUS_M:
                started = time.monotonic()
                try:
                    footprints = merge_footprints(
                        footprints, await footprints_near(client, found.point)
                    )
                except SourceError as exc:
                    sources.append(_outcome(structures.SOURCE, started, "failed", exc.code))
                else:
                    sources.append(_outcome(structures.SOURCE, started, "ok"))
    decision = decide(
        pin, footprints, key, found, radius_m=radius_m, margin_m=margin_m, use_pin=use_pin
    )
    dwelt: dict[str, Any] | None = None
    if dwelling is not None and parts is not None and key is not None:
        from basis.geo import pin_dwelling  # the tier reads this module's records

        if pin_dwelling.wants_dwelling(decision, found, footprints, key):
            got, _ = await pin_dwelling.dwelling_tie(
                client, key, parts[0], parts[1], footprints, sources, dwelling
            )
            dwelt = pin_dwelling.record(got)
            if got.footprint is not None:
                decision = by_record(pin, got.footprint, footprints, radius_m, margin_m, "dwelling")
    geocoded: dict[str, Any] | None = None
    look_also: tuple[float, float] | None = None
    if (
        geocoder is not None
        and address is not None
        and parts is not None
        and key is not None
        and wants_record(decision, found, footprints, key)
    ):
        from basis.geo import pin_geocode  # the tier reads this module's records

        second = await pin_geocode.second_look(
            client,
            geocoder,
            address,
            parts,
            key,
            pin,
            footprints,
            found,
            sources,
            radius_m=radius_m,
            margin_m=margin_m,
        )
        geocoded = second.record
        footprints = list(second.footprints)
        look_also = second.point
        if second.decision is not None:
            decision = second.decision
            if decision.status != "refused" and second.found is not None:
                found = second.found  # the address point the records round it found
    parcel: dict[str, Any] | None = None
    if parcels is not None and key is not None and wants_record(decision, found, footprints, key):
        from basis.geo import pin_parcel  # the tier reads this module's records

        tie = await pin_parcel.parcel_tie(client, parcels, key, pin, footprints, sources)
        if tie.footprint is None and look_also is not None and ground_m(pin, look_also) > NEAR_M:
            # The lots round the geocoder's point (EVAL_REPORT 177): the search's point may be
            # far from the house, and a lot 200 m round it then never carries the address.
            tie = await pin_parcel.parcel_tie(client, parcels, key, look_also, footprints, sources)
        parcel = pin_parcel.record(tie)
        if tie.footprint is not None:
            decision = by_parcel(pin, tie.footprint, footprints, radius_m, margin_m)
    building = None
    if decision.footprint is not None:
        building = {
            "outline": [[round(x, 7), round(y, 7)] for x, y in decision.footprint.ring],
            "area_m2": round(decision.footprint.area_m2, 1),
            "address_on_record": decision.footprint.address_key is not None
            and decision.footprint.address_key == key,
        }
    why, code = decision.why, decision.code
    if parts is None and decision.status != "on_building":
        box = "the address has no house number and street (a box or a route)"
        why = f"{box}; {why}" if why else box
    return {
        "status": decision.status,
        "by": decision.by,
        "searched": list(pin),
        "point": None if decision.point is None else [round(v, 7) for v in decision.point],
        "moved_m": decision.moved_m,
        "building": building,
        "address_point": None
        if found is None
        else {
            "found": found.point is not None,
            "to_search_m": None if found.point is None else round(ground_m(pin, found.point), 1),
            "placement": found.placement,
            "places": found.candidates,
            "direction_dropped": found.direction_dropped,
            "spelling_close": found.spelling_close,
        },
        "why": why,
        "code": code,
        "disagreement": decision.disagreement,
        **({} if parcel is None else {"parcel": parcel}),
        **({} if geocoded is None else {"geocoder": geocoded}),
        **({} if dwelt is None else {"dwelling": dwelt}),
        "sources": sources,
    }


def wants_record(
    decision: Decision,
    found: AddressPoint | None,
    footprints: Sequence[Footprint],
    key: str,
) -> bool:
    """Whether the check refused for want of a record, so a further tier may be asked (the
    parcel, EVAL_REPORT 174; the geocoder, 177): no address point ties a building (028) or the
    point is on none (030). Two address points or two footprints carrying the typed address is
    the records disagreeing, not a record missing (EVAL_REPORT 140.9): no tier settles it."""
    return (
        decision.status == "refused"
        and decision.code in (E.GEO_PIN_NO_ADDRESS_POINT, E.GEO_PIN_OFF_BUILDING)
        and (found is None or found.code != E.GEO_PIN_AMBIGUOUS)
        and sum(f.address_key == key and f.area_m2 >= MIN_BUILDING_M2 for f in footprints) < 2
    )


def by_parcel(
    pin: tuple[float, float],
    footprint: Footprint,
    footprints: Sequence[Footprint],
    radius_m: float,
    margin_m: float,
) -> Decision:
    """The decision when the one building on the one lot carrying the address is the answer
    (:mod:`basis.geo.pin_parcel`): on it, or moved onto it, with the pin's own building kept
    as ``disagreement`` when the pin sat on another."""
    return by_record(pin, footprint, footprints, radius_m, margin_m, "parcel")


def by_record(
    pin: tuple[float, float],
    footprint: Footprint,
    footprints: Sequence[Footprint],
    radius_m: float,
    margin_m: float,
    by: str,
) -> Decision:
    """The decision when a tier named ``footprint`` (``by``: ``parcel``, ``dwelling``): on it,
    or moved onto it, with the pin's own building kept as ``disagreement`` when the pin sat on
    another."""
    if inside(pin, footprint.ring):
        return Decision("on_building", by, footprint, pin, 0.0)
    at_pin = pick_building(footprints, pin, radius_m=radius_m, margin_m=margin_m)
    disagreement = None
    if at_pin.footprint is not None and at_pin.distance_m == 0.0:
        disagreement = "the search's pin is on another building"
    point = interior_point(footprint.ring)
    return Decision(
        "moved",
        by,
        footprint,
        point,
        round(ground_m(pin, point), 1),
        disagreement=disagreement,
    )
