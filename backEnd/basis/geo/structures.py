"""The building footprint on record at a point: a second source beside the lidar shell
(EVAL_REPORT 133; ``GEO_STRUCTURE``).

**USA Structures** (Oak Ridge National Laboratory and FEMA) is one polygon layer of building
footprints for the country, drawn from aerial imagery and regularised, answered per point by
its hosted feature service. Section 105 scored it as an *outline* source and it lost to the
lidar; section 130.3 measured what it is good for: it says which building stands at a point and
roughly how large it is (its area is off by 13 % on average against a county's own outlines,
44 % at worst), which is enough to tell that a drafted roof of a quarter or four times that
size is not this building's roof. Nothing is drafted or priced from it.

:func:`structure_at` asks for the footprints within :data:`RADIUS_M` of the point and keeps one
(:func:`pick`): the footprint that holds the point, else the one whose outline is nearest
within :data:`NEAR_M`. The gather stores it beside the shell (:func:`as_record`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from basis.errors.codes import E
from basis.geo.geometry import ellipsoid_area_m2, point_in_ring
from basis.geo.http import PoliteClient, SourceError

SOURCE: Final = "us-usa-structures"
NAME: Final = "USA Structures"
URL: Final = (
    "https://services2.arcgis.com/FiaPA4ga0iQKduv3/ArcGIS/rest/services/"
    "USA_Structures_View/FeatureServer/0/query"
)
FIELDS: Final = "OCC_CLS,PRIM_OCC,HEIGHT,SOURCE,IMAGE_DATE"
CREDIT: Final = (
    "Oak Ridge National Laboratory (ORNL); Federal Emergency Management Agency (FEMA) "
    "Geospatial Response Office: USA Structures"
)
#: The hosted view states CC BY 4.0; data.gov lists the same data as a US government work.
TERMS_CLASS: Final = "open-with-credit"
TERMS_URL: Final = "https://gis-fema.hub.arcgis.com/pages/usa-structures"
#: How far round the point the service is asked. A pin is put on the building, so its
#: footprint is at the point or a few metres off (the layer's own offset from a county's
#: outlines, section 130.3); the radius only has to reach the nearest outline.
RADIUS_M: Final = 30.0
#: A point outside every footprint takes the nearest one only this close: farther, the
#: footprint is more likely the neighbour's than this building's.
NEAR_M: Final = 10.0
#: Smaller polygons are digitising slivers, not buildings (the layer's own floor is 450 SF).
MIN_AREA_M2: Final = 10.0

LonLat = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Structure:
    ring: tuple[LonLat, ...]  # the outer ring, open
    area_m2: float
    distance_m: float  # from the point to the outline; 0 when the point is inside
    occupancy: str | None
    occupancy_class: str | None
    height_m: float | None
    footprint_source: str | None
    image_date: str | None


def outer_rings(geometry: object) -> list[list[LonLat]]:
    """The outer ring of every part of a GeoJSON polygon or multipolygon, open (the closing
    point dropped); nothing for anything else."""
    if not isinstance(geometry, Mapping):
        return []
    kind, coordinates = geometry.get("type"), geometry.get("coordinates")
    if not isinstance(coordinates, list):
        return []
    parts = [coordinates] if kind == "Polygon" else coordinates if kind == "MultiPolygon" else []
    rings: list[list[LonLat]] = []
    for part in parts:
        if not isinstance(part, list) or not part or not isinstance(part[0], list):
            continue
        try:
            ring = [(float(p[0]), float(p[1])) for p in part[0]]
        except (TypeError, ValueError, IndexError):
            continue
        if any(not (math.isfinite(x) and math.isfinite(y)) for x, y in ring):
            continue
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def _metres(point: LonLat, origin: LonLat) -> tuple[float, float]:
    k = math.cos(math.radians(origin[1]))
    return (
        math.radians(point[0] - origin[0]) * 6_371_008.8 * k,
        math.radians(point[1] - origin[1]) * 6_371_008.8,
    )


def outline_distance_m(at: LonLat, ring: Iterable[LonLat]) -> float:
    """The ground distance from ``at`` to the ring's outline (0 when the point is inside)."""
    points = list(ring)
    if point_in_ring(at[0], at[1], points):
        return 0.0
    local = [_metres(p, at) for p in points]
    best = math.inf
    for (ax, ay), (bx, by) in zip(local, [*local[1:], local[0]], strict=True):
        dx, dy = bx - ax, by - ay
        length = dx * dx + dy * dy
        t = 0.0 if length == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / length))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _date(value: object) -> str | None:
    """The image date as the layer gives it: text, or milliseconds since 1970."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    from datetime import UTC, datetime

    try:
        return datetime.fromtimestamp(value / 1000, UTC).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def pick(features: Iterable[Mapping[str, Any]], at: LonLat) -> Structure | None:
    """The footprint that holds ``at`` (the smallest, where footprints overlap), else the one
    whose outline is nearest within :data:`NEAR_M` (ties to the larger); ``None`` when there is
    neither. Footprints under :data:`MIN_AREA_M2` are not buildings the layer keeps."""
    best: tuple[tuple[float, float], Structure] | None = None
    for feature in features:
        props = feature.get("properties")
        props = props if isinstance(props, Mapping) else {}
        for ring in outer_rings(feature.get("geometry")):
            area = ellipsoid_area_m2([ring])
            if area < MIN_AREA_M2:
                continue
            distance = outline_distance_m(at, ring)
            if distance > NEAR_M:
                continue
            # Inside: the smallest footprint holding the point. Outside: the nearest, then
            # the larger.
            order = (0.0, area) if distance == 0 else (distance, -area)
            if best is not None and order >= best[0]:
                continue
            best = (
                order,
                Structure(
                    ring=tuple(ring),
                    area_m2=round(area, 1),
                    distance_m=round(distance, 1),
                    occupancy=_text(props.get("PRIM_OCC")),
                    occupancy_class=_text(props.get("OCC_CLS")),
                    height_m=_number(props.get("HEIGHT")),
                    footprint_source=_text(props.get("SOURCE")),
                    image_date=_date(props.get("IMAGE_DATE")),
                ),
            )
    return None if best is None else best[1]


async def structure_at(client: PoliteClient, lon: float, lat: float) -> Structure | None:
    """The footprint on record at the point, or ``None`` when the layer has none there.
    Raises :class:`SourceError` when the service does not give a usable answer."""
    params: dict[str, str | int | float] = {
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(RADIUS_M),
        "units": "esriSRUnit_Meter",
        "outFields": FIELDS,
        "outSR": "4326",
        "f": "geojson",
    }
    answer = (await client.get(URL, params)).json()
    if not isinstance(answer, dict) or "error" in answer:
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            f"the structures query failed: {str(answer)[:200]}",
            url=URL,
        )
    features = answer.get("features")
    if not isinstance(features, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE, "the structures layer answered without features", url=URL
        )
    return pick([f for f in features if isinstance(f, dict)], (lon, lat))


def as_record(found: Structure) -> dict[str, Any]:
    """The footprint as the gather stores it beside the shell (JSON)."""
    return {
        "source": SOURCE,
        "name": NAME,
        "area_m2": found.area_m2,
        "distance_m": found.distance_m,
        "outline": [[lon, lat] for lon, lat in found.ring],
        "occupancy": found.occupancy,
        "occupancy_class": found.occupancy_class,
        "height_m": found.height_m,
        "footprint_source": found.footprint_source,
        "image_date": found.image_date,
        "credit": CREDIT,
        "terms_class": TERMS_CLASS,
        "terms_url": TERMS_URL,
    }
