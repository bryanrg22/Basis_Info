"""The parcel tier of the placement check (``CAPTURE_PIN_PARCEL``, EVAL_REPORT 174; off).

The placement check (:mod:`basis.geo.pin_check`, EVAL_REPORT 140) ties a typed address to a
building by two records: the national address point for the typed number and street, else the
one footprint whose recorded address is the typed one. Where neither holds the address it
refuses, and the pin stays where the search put it. This tier asks a third record, the county
roll, in the states whose open parcel layer carries the lot's site address
(``sources.json`` ``kind: parcels`` with ``fields.address``):

1. the lots within :data:`PARCEL_RADIUS_M` of the searched point whose site address is the typed
   number and street (compared as the check compares addresses, USPS Publication 28 forms);
2. exactly one such lot, else nothing is tied (none on record, or two lots carrying it);
3. the building footprints on record standing on that lot (a footprint's interior point inside
   the lot's polygon, :data:`basis.geo.pin_check.MIN_BUILDING_M2` or larger);
4. exactly one, else nothing is tied: a lot with a house and a garage names no single building,
   and choosing the larger would be a guess by size (EVAL_REPORT 140.9).

It runs only after the two records refused for want of a record
(``E.GEO_PIN_NO_ADDRESS_POINT``, a point on a building no record names;
``E.GEO_PIN_OFF_BUILDING``, a point on no building), never over a building a record named, never
where two address points (``E.GEO_PIN_AMBIGUOUS``) or two footprints near carry the typed
address (the records disagree; a lot does not settle that).
Nothing is guessed: whatever does not hold leaves the refusal as it was, with this tier's reason
beside it. A parcel layer that fails is recorded and the check goes on.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from basis.errors.codes import E
from basis.geo import pin_check as pc
from basis.geo import registry
from basis.geo.geometry import geojson_bounds, point_in_geojson
from basis.geo.http import PoliteClient, SourceError

#: How far from the searched point a lot is looked for: the Census geocoder's street-range pin
#: is a median 32 m and a 90th percentile 176 m from the house's outline (EVAL_REPORT 140.4).
PARCEL_RADIUS_M: Final = 200.0
#: The refusals this tier may answer: no record names a building (028), no building near (030).
ANSWERS: Final = frozenset({E.GEO_PIN_NO_ADDRESS_POINT, E.GEO_PIN_OFF_BUILDING})


@dataclass(frozen=True, slots=True)
class ParcelTie:
    """What the lots said: the one building on the one lot carrying the address, or why not."""

    footprint: pc.Footprint | None
    source_id: str | None = None
    parcel_id: str | None = None
    lots: int = 0
    buildings: int = 0
    why: str | None = None
    #: The buildings standing on the lot (for the record and the evaluation's variants).
    on_lot: tuple[pc.Footprint, ...] = ()
    #: How the lot's site address matched the typed one (:func:`match_lots`).
    match: str | None = None


def layers_for(sources: Sequence[registry.Source], lon: float, lat: float) -> list[registry.Source]:
    """The parcel layers covering the point whose lots carry a site address."""
    return [
        s
        for s in registry.covering(sources, lat, lon, "parcels")
        if s.protocol == "arcgis-feature" and s.fields is not None and s.fields.address
    ]


def lot_key(text: object) -> str | None:
    """A lot's site address in the check's comparable form, or None when it has no number."""
    parts = pc.split_line(str(text or ""))
    return None if parts is None else pc.address_key(*parts)


def lots_carrying(
    features: Sequence[Mapping[str, Any]], field: str, key: str
) -> list[Mapping[str, Any]]:
    """The lots whose site address is ``key``, each once (a lot split into two features by the
    layer, same id or same polygon, is one lot)."""
    seen: set[str] = set()
    out: list[Mapping[str, Any]] = []
    for feature in features:
        props = feature.get("properties") or {}
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or lot_key(props.get(field)) != key:
            continue
        ident = str(geometry.get("coordinates"))
        if ident in seen:
            continue
        seen.add(ident)
        out.append(feature)
    return out


#: The widest span of numbers a lot's site address may name as one range ("351-353").
RANGE_MAX: Final = 20


def number_in_range(typed: str, recorded: str) -> bool:
    """Whether a lot's site number that names a range or a pair (``"351-353"``,
    ``"2350/2352"``; the second number larger, at most :data:`RANGE_MAX` on) holds the typed
    plain number: one of the two, or between them on the same side of the street (the same
    parity as the first). A typed number that is not plain, or a recorded one that is not a
    range (Queens' "101-34", the second smaller), never matches here."""
    if not typed.isdigit():
        return False
    found = re.fullmatch(r"(\d+)\s*[-/]\s*(\d+)", recorded.strip())
    if found is None:
        return False
    low, high, n = int(found[1]), int(found[2]), int(typed)
    if not (low < high <= low + RANGE_MAX):
        return False
    return n in (low, high) or (low < n < high and n % 2 == low % 2)


def match_lots(
    features: Sequence[Mapping[str, Any]], field: str, key: str
) -> tuple[list[Mapping[str, Any]], str | None]:
    """The lots whose site address is the typed one, and how it matched, in order (the first
    order with any lot is the answer): ``exact`` (the check's comparable form,
    :func:`lots_carrying`); ``direction_dropped`` (the same number and street with the
    directions left out, where one of the two names none: a roll that writes "52 MARKET ST" for
    "52 N Market St", never "52 S MARKET ST");
    ``number_range`` (the same street, the lot's number a range or pair holding the typed one:
    "351-353 FARMINGTON AVE"). EVAL_REPORT 177 found each spelling at a public house. Two lots
    at any order are still two lots: nothing is tied."""
    exact = lots_carrying(features, field, key)
    if exact:
        return exact, "exact"
    number, _, street = key.partition("|")
    loose_street = pc.street_key(street, directions=False)

    def first(test: Any) -> list[Mapping[str, Any]]:
        seen: set[str] = set()
        out: list[Mapping[str, Any]] = []
        for feature in features:
            props = feature.get("properties") or {}
            geometry = feature.get("geometry")
            parts = pc.split_line(str(props.get(field) or ""))
            if not isinstance(geometry, dict) or parts is None or not test(*parts):
                continue
            ident = str(geometry.get("coordinates"))
            if ident not in seen:
                seen.add(ident)
                out.append(feature)
        return out

    typed_has_direction = street != loose_street

    def without_direction(n: str, st: str) -> bool:
        if pc.number_key(n) != number or pc.street_key(st, directions=False) != loose_street:
            return False
        # Only where one of the two names no direction: "52 S MARKET ST" is not "52 N Market".
        lot_has_direction = pc.street_key(st) != pc.street_key(st, directions=False)
        return not (typed_has_direction and lot_has_direction)

    dropped = first(without_direction)
    if dropped:
        return dropped, "direction_dropped"
    ranged = first(lambda n, st: pc.street_key(st) == street and number_in_range(number, n))
    if ranged:
        return ranged, "number_range"
    return [], None


def buildings_on(footprints: Sequence[pc.Footprint], lot: Mapping[str, Any]) -> list[pc.Footprint]:
    """The footprints standing on the lot: an interior point inside its polygon."""
    out = []
    for f in footprints:
        if f.area_m2 < pc.MIN_BUILDING_M2 or len(f.ring) < 3:
            continue
        try:
            x, y = pc.interior_point(f.ring)
        except ValueError:
            continue
        if point_in_geojson(x, y, lot["geometry"]):
            out.append(f)
    return list(dict.fromkeys(out))


def lot_centre_and_reach(lot: Mapping[str, Any]) -> tuple[tuple[float, float], float]:
    """The lot box's centre and the ground distance from it to the box's corner."""
    west, south, east, north = geojson_bounds(dict(lot["geometry"]))
    centre = ((west + east) / 2, (south + north) / 2)
    return centre, pc.ground_m(centre, (east, north))


async def lots_near(
    client: PoliteClient, source: registry.Source, at: tuple[float, float], radius_m: float
) -> list[dict[str, Any]]:
    """The layer's lots within ``radius_m`` of ``at`` with their site address. Raises
    :class:`SourceError` when the layer does not answer usably."""
    assert source.fields is not None and source.fields.address is not None
    url = f"{source.url.rstrip('/')}/query"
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
                "outFields": ",".join(dict.fromkeys([source.fields.id, source.fields.address])),
                "returnGeometry": "true",
                "outSR": "4326",
                "f": "geojson",
            },
        )
    ).json()
    features = answer.get("features") if isinstance(answer, dict) else None
    if not isinstance(answer, dict) or "error" in answer or not isinstance(features, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, f"the parcel query failed: {str(answer)[:200]}", url=url
        )
    return [f for f in features if isinstance(f, dict)]


async def parcel_tie(
    client: PoliteClient,
    sources: Sequence[registry.Source],
    key: str,
    pin: tuple[float, float],
    footprints: Sequence[pc.Footprint],
    outcomes: list[dict[str, Any]],
    *,
    radius_m: float = PARCEL_RADIUS_M,
) -> ParcelTie:
    """The one building on the one lot near ``pin`` whose site address is ``key`` (module
    docstring). ``footprints`` are those the check already read; the lot's own are read when
    it reaches beyond them. Each layer asked is recorded in ``outcomes``."""
    layers = layers_for(sources, pin[0], pin[1])
    if not layers:
        return ParcelTie(None, why="no open parcel layer with site addresses covers the point")
    for source in layers:
        assert source.fields is not None and source.fields.address is not None
        started = time.monotonic()
        try:
            features = await lots_near(client, source, pin, radius_m)
        except SourceError as exc:
            outcomes.append(_outcome(source.id, started, "failed", exc.code))
            continue
        lots, how = match_lots(features, source.fields.address, key)
        outcomes.append(_outcome(source.id, started, "ok" if lots else "none"))
        if not features:
            continue  # the layer has nothing here: the next layer, if any
        if not lots:
            return ParcelTie(
                None,
                source.id,
                why=f"no lot within {radius_m:g} m carries the typed address",
            )
        if len(lots) > 1:
            return ParcelTie(
                None,
                source.id,
                lots=len(lots),
                why=f"{len(lots)} lots carry the typed address",
                match=how,
            )
        lot = lots[0]
        props = lot.get("properties") or {}
        parcel_id = None if props.get(source.fields.id) is None else str(props[source.fields.id])
        centre, reach = lot_centre_and_reach(lot)
        here = list(footprints)
        if pc.ground_m(pin, centre) + reach > pc.NEAR_M:
            started = time.monotonic()
            try:
                more = await pc.footprints_near(client, centre, max(reach + 10.0, 30.0))
            except SourceError as exc:
                outcomes.append(_outcome("us-usa-structures", started, "failed", exc.code))
                return ParcelTie(
                    None,
                    source.id,
                    parcel_id,
                    1,
                    why="the lot's buildings could not be read",
                    match=how,
                )
            outcomes.append(_outcome("us-usa-structures", started, "ok" if more else "none"))
            here = pc.merge_footprints(here, more)
        on_lot = buildings_on(here, lot)
        if len(on_lot) != 1:
            why = (
                "no building on record stands on the lot carrying the address"
                if not on_lot
                else f"{len(on_lot)} buildings stand on the lot carrying the address"
            )
            return ParcelTie(
                None, source.id, parcel_id, 1, len(on_lot), why, tuple(on_lot), match=how
            )
        return ParcelTie(on_lot[0], source.id, parcel_id, 1, 1, on_lot=tuple(on_lot), match=how)
    return ParcelTie(None, why="the parcel layers could not be read or have no lot here")


def _outcome(source: str, started: float, status: str, code: str | None = None) -> dict[str, Any]:
    return {
        "source": source,
        "status": status,
        "code": code,
        "seconds": round(time.monotonic() - started, 2),
    }


def record(tie: ParcelTie) -> dict[str, Any]:
    """The tier's answer as stored on the check (``placement_check.parcel``)."""
    return {
        "tied": tie.footprint is not None,
        "source": tie.source_id,
        "parcel_id": tie.parcel_id,
        "lots": tie.lots,
        "buildings": tie.buildings,
        "why": tie.why,
        "match": tie.match,
    }


__all__ = [
    "ANSWERS",
    "PARCEL_RADIUS_M",
    "ParcelTie",
    "buildings_on",
    "layers_for",
    "lot_key",
    "lots_carrying",
    "match_lots",
    "number_in_range",
    "parcel_tie",
    "record",
]
