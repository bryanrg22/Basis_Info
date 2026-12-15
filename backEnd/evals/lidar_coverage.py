"""``python -m evals.lidar_coverage``: how often the public lidar gives Basis a building's shell
across the country, and what the product does where it does not (EVAL_REPORT 130).

Every exterior draft (siding, roof, gutter: :mod:`basis.domain.measure_drafts`) rests on the
federal lidar. The measured houses of sections 103 to 129 were chosen because they have
drawings, not because they are typical addresses, so they say how good a shell is and not how
often there is one. This run asks the second question in three stages, each of which can be
run alone:

``availability``
    Every 2020 Census block group's centre of population (the Census Bureau's
    ``CenPop2020_Mean_BG.txt``) against the project index the product reads
    (:func:`basis.geo.lidar.load_index`), with the product's own ranking
    (:func:`basis.geo.lidar.rank_projects`). No tile is read: this is the share of people who
    live where the index lists a project, and the year of the newest one. Beside it, from
    the product's registry of the other public sources (:mod:`basis.geo.registry`): the share
    of people inside an open parcel layer and inside a government photograph of each pixel
    class. A registry entry counts where its box holds the point and the point is in the
    entry's own state (the product asks by the box alone; a neighbouring state's layer then
    answers with nothing), so these are the most each source can give, not what it gives.

``houses``
    Block groups drawn with probability proportional to their population (with replacement,
    seeded: the first ``k`` draws are themselves such a sample, so a run stopped early is still
    valid). At each, the residential building nearest the centre of population in the federal
    USA Structures layer (Oak Ridge National Laboratory and FEMA) is the house and a point
    inside its footprint is the pin. The tiles are then read exactly as the product reads them
    where no parcel is on file (:func:`basis.geo.shell.read_points` over the box
    :data:`basis.geo.gather.LIDAR_NO_PARCEL_HALF_M` each way from the pin), the shell is
    derived (:func:`basis.geo.shell.derive`, the defaults) and handed to
    :func:`basis.domain.measure_drafts.exterior_drafts`: the outcome is which priced rows would
    get a drafted measurement. Every house's points are cached, so ``report`` scores offline.

``calibrate``
    The same federal footprint against a county's own roof outlines (the Fairfax houses of
    :mod:`evals.outline_eval`), to say how far the footprint itself can be trusted.

``newer``
    A candidate, not the product. The product reads a project's year from the four digits in
    its name and ranks a name without them after every dated one. The work units named since
    about 2020 end in a letter and two digits (``_D22``, ``_B23``): the newest surveys, ranked
    last. :func:`suffix_year` reads those two digits as the year (against the USGS work-unit
    table, WESM, collection ended in that year on 138 of the 236 such names it lists and in
    the next year on 76). ``availability`` counts the people whose first project that changes;
    this stage reads the changed houses again with the production reader ranking by it
    (:func:`ranking`), and ``report`` sets the two readings of the same houses side by side.

``fixes``
    The two defects section 130.4 found, each fixed behind a setting (EVAL_REPORT 131):
    every cached house (of the run ``--from`` names) scored again with ``GEO_SHELL_PIECES``
    ``all`` and ``one`` and
    ``MEASURE_DRAFTS_CUT_ROOF`` ``draft`` and ``refuse``, side by side, with the area of the
    outline drawn beside the area of the roof's cells (a shell whose outline is one piece of
    its roof shows there), and, where a readings file is given, how many of the drafts a
    reader called wrong each setup still drafts. The setup with both off must equal the
    stored result of every house: the stage counts the houses where it does not.

``report`` reads what the stages left and writes ``lidar_coverage.md`` and ``.json`` with an
eval-run record.

**What is and is not measured.** There is no ground truth at a random address. The run
measures whether a draft is produced and why not; whether the drafted roof outline is the
building the federal footprint shows (their overlap, with the 50 % rule of the ISPRS benchmark
as "the same building"); and the cost of asking. It does not measure the error of a drafted
quantity: that is sections 105, 110 and 128, on houses with drawings.

Public data only: Census centres of population, 3DEP lidar, USA Structures. Nothing is paid
and no study or client is involved. The houses are private homes, so their points, pins and
footprints are written under the private data directory and never to the repository.

Usage (from ``backEnd/``)::

    uv run python -m evals.lidar_coverage availability --out DIR --block-groups FILE
    uv run python -m evals.lidar_coverage houses --out DIR --block-groups FILE --n 200
    uv run python -m evals.lidar_coverage calibrate --out DIR
    uv run python -m evals.lidar_coverage newer --out DIR
    uv run python -m evals.lidar_coverage report --out DIR
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import contextlib
import csv
import itertools
import json
import math
import os
import random
import re
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import datum, lidar, registry, shell
from basis.geo import outline as ol
from basis.geo.gather import LIDAR_NO_PARCEL_HALF_M
from basis.geo.geometry import ellipsoid_area_m2, geojson_bounds, to_mercator
from basis.geo.http import PoliteClient, SourceError
from evals import measure_points, record
from evals import outline_eval as oe
from evals import site_truth as st
from evals.outline_points import house_outline, interior_point

COMPONENT: Final = "lidar_coverage"
VERSION: Final = "v1"
SEED: Final = 130
MAX_NODES: Final = 64  # Settings.geo_lidar_max_nodes' default

STRUCTURES_URL: Final = measure_points.STRUCTURES_URL
STRUCTURES_FIELDS: Final = "OCC_CLS,PRIM_OCC,SQMETERS,HEIGHT,SOURCE,IMAGE_DATE,VAL_METHOD"
RESIDENTIAL: Final = "Residential"
#: The search widens until a residential building is found: a centre of population can sit in
#: a street, a park or a field.
HOUSE_RADII_M: Final = (100, 400, 1600)
#: Smaller footprints are sheds and detached garages, not dwellings.
MIN_HOUSE_M2: Final = 50.0
CALIBRATE_RADIUS_M: Final = 30
#: The ISPRS benchmark's rule for "the same building".
SAME_BUILDING_IOU: Final = 0.5
#: The drafted roof's plan area over the federal footprint's. The footprint's own area is off
#: by 13 % on average against a county's outlines and by 44 % at worst (the ``calibrate``
#: stage), so a roof under half or over twice the footprint is not the footprint's error: the
#: shell drew part of the building, or the building and what stands beside it.
AREA_AGREES: Final = (0.5, 2.0)
#: Failures of the network, not of the source: retried, and never counted as coverage.
TRANSIENT: Final = frozenset({E.GEO_SOURCE_HTTP, E.GEO_SOURCE_TIMEOUT})
LABELS: Final = ("siding", "roof", "gutter")
LonLat = tuple[float, float]

#: Census state FIPS codes to postal abbreviations (the 50 states, DC and Puerto Rico: what
#: the centres-of-population file holds).
STATES: Final[dict[str, str]] = {
    pair[:2]: pair[3:]
    for pair in (
        "01:AL 02:AK 04:AZ 05:AR 06:CA 08:CO 09:CT 10:DE 11:DC 12:FL 13:GA 15:HI 16:ID 17:IL "
        "18:IN 19:IA 20:KS 21:KY 22:LA 23:ME 24:MD 25:MA 26:MI 27:MN 28:MS 29:MO 30:MT 31:NE "
        "32:NV 33:NH 34:NJ 35:NM 36:NY 37:NC 38:ND 39:OH 40:OK 41:OR 42:PA 44:RI 45:SC 46:SD "
        "47:TN 48:TX 49:UT 50:VT 51:VA 53:WA 54:WV 55:WI 56:WY 72:PR"
    ).split()
}

#: What the product does at each outcome (read from ``basis.geo.gather``,
#: ``basis.activities.draft_inputs`` and ``basis.domain.measure_drafts``), for the report.
WHAT_HAPPENS: Final[dict[str, str]] = {
    "drafted": "siding, roof and gutter are each priced on a drafted measurement, flagged for "
    "the engineer to verify",
    "partial": "the rows the shell could draft are drafted; each other row keeps the appraisal "
    "formula and says which part was refused",
    "refused": "no row is drafted: each keeps the appraisal formula and carries the refusal's code",
    "no_points": "the gather records that there is no lidar here; every row keeps the appraisal "
    "formula",
    "no_project": "the gather records that there is no lidar here; every row keeps the "
    "appraisal formula",
    "lidar_failed": "the gather records the source's failure as an incident; every row keeps "
    "the appraisal formula",
}


# ------------------------------------------------------------------ the population


@dataclass(frozen=True, slots=True)
class BlockGroup:
    geoid: str
    state: str  # the two-digit FIPS code
    population: int
    lat: float
    lon: float


def read_block_groups(path: Path) -> list[BlockGroup]:
    """The Census file's block groups with anyone living in them (an empty one has no centre
    of population worth asking about and can never be drawn)."""
    groups: list[BlockGroup] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            population = int(row["POPULATION"])
            if population <= 0:
                continue
            groups.append(
                BlockGroup(
                    geoid=row["STATEFP"] + row["COUNTYFP"] + row["TRACTCE"] + row["BLKGRPCE"],
                    state=row["STATEFP"],
                    population=population,
                    lat=float(row["LATITUDE"]),
                    lon=float(row["LONGITUDE"]),
                )
            )
    return groups


def draw(groups: Sequence[BlockGroup], n: int, seed: int = SEED) -> list[int]:
    """``n`` block groups (their positions in ``groups``) drawn independently with probability
    proportional to population, with replacement. The draws are in order and independent, so
    the first ``k`` of them are a sample of the same kind."""
    if n < 0:
        raise ValueError("cannot draw a negative number of block groups")
    if not groups:
        raise ValueError("no block group to draw from")
    cumulative = list(itertools.accumulate(g.population for g in groups))
    rng = random.Random(seed)
    last = len(groups) - 1
    return [
        min(last, bisect.bisect_right(cumulative, rng.random() * cumulative[-1])) for _ in range(n)
    ]


# ------------------------------------------------------------------ the project index


class ProjectIndex:
    """The lidar project index with each project's bounding box kept, so a point is tested
    only against the projects whose box holds it. :meth:`ranked` is
    :func:`basis.geo.lidar.rank_projects` on those: the same projects in the same order."""

    def __init__(self, features: Sequence[dict[str, Any]]) -> None:
        self._features = [f for f in features if isinstance(f.get("geometry"), dict)]
        boxes = [geojson_bounds(f["geometry"]) for f in self._features]
        self._boxes = np.asarray(boxes, dtype=np.float64).reshape(len(boxes), 4)

    def __len__(self) -> int:
        return len(self._features)

    def ranked(self, lon: float, lat: float) -> list[dict[str, Any]]:
        b = self._boxes
        hit = np.nonzero((b[:, 0] <= lon) & (lon <= b[:, 2]) & (b[:, 1] <= lat) & (lat <= b[:, 3]))
        return lidar.rank_projects([self._features[int(i)] for i in hit[0]], lon, lat)


def _name(feature: Mapping[str, Any]) -> str:
    return str((feature.get("properties") or {}).get("name", ""))


_SUFFIX_YEAR: Final = re.compile(r"_[A-Z](\d{2})$")
#: The product's own rule, kept by name: inside :func:`ranking` ``lidar.project_year`` is the
#: candidate, which must not call itself.
_PRODUCT_YEAR: Final = lidar.project_year


def suffix_year(name: str) -> int | None:
    """:func:`basis.geo.lidar.project_year`, and for a name that has no four-digit year and
    ends in a letter and two digits (``AL_SWCentral_1_B22``), 2000 plus the digits."""
    year = _PRODUCT_YEAR(name)
    if year is not None:
        return year
    found = _SUFFIX_YEAR.search(name)
    return None if found is None else 2000 + int(found.group(1))


@contextlib.contextmanager
def ranking(year_of: Callable[[str], int | None]) -> Iterator[None]:
    """Within the block the product's own ranking (and so its reader) takes a project's year
    from ``year_of``: the candidate measured through the production code path."""
    kept = lidar.project_year
    lidar.project_year = year_of  # type: ignore[assignment]
    try:
        yield
    finally:
        lidar.project_year = kept


PIXEL_CLASSES: Final = (
    "sharp (15 cm or finer)",
    "fair (to 35 cm)",
    "coarse (the rest)",
    "no government photograph",
)


def other_sources(
    sources: Sequence[registry.Source], state: str, lat: float, lon: float
) -> tuple[bool, int]:
    """Whether an open parcel layer can answer at the point, and the best pixel class
    (0 sharp, 1 fair, 2 coarse, 3 none) of the government photographs that can: the entries
    whose box holds the point and that are national or the point's own state's."""

    def here(kind: registry.Kind) -> list[registry.Source]:
        return [
            s
            for s in registry.covering(sources, lat, lon, kind)
            if "US" in s.states or state in s.states
        ]

    photographs = here("imagery")
    return bool(here("parcels")), min((s.pixel_class for s in photographs), default=3)


def availability(
    groups: Sequence[BlockGroup],
    index: ProjectIndex,
    sources: Sequence[registry.Source] | None = None,
) -> list[dict[str, Any]]:
    """One row a block group: how many projects' outlines hold its centre of population, the
    one the product would read first, and what the registry's other sources can give there."""
    listed = registry.load() if sources is None else sources
    rows: list[dict[str, Any]] = []
    for g in groups:
        parcels, pixels = other_sources(listed, STATES.get(g.state, g.state), g.lat, g.lon)
        ranked = index.ranked(g.lon, g.lat)
        first = _name(ranked[0]) if ranked else None
        with ranking(suffix_year):
            other = index.ranked(g.lon, g.lat)
        candidate = _name(other[0]) if other else None
        rows.append(
            {
                "geoid": g.geoid,
                "state": g.state,
                "population": g.population,
                "projects": len(ranked),
                "newest": first,
                "year": None if first is None else lidar.project_year(first),
                "newest_by_suffix": candidate,
                "year_by_suffix": None if candidate is None else suffix_year(candidate),
                "parcel_layer": parcels,
                "pixel_class": pixels,
            }
        )
    return rows


#: The newest project's year, in bands: label, first year, last year.
YEAR_BANDS: Final[tuple[tuple[str, int, int], ...]] = (
    ("2020 or later", 2020, 9999),
    ("2017 to 2019", 2017, 2019),
    ("2013 to 2016", 2013, 2016),
    ("2012 or earlier", 0, 2012),
)
UNDATED: Final = "no year in the project's name"
NO_PROJECT: Final = "no project"


def year_band(projects: int, year: int | None) -> str:
    if projects <= 0:
        return NO_PROJECT
    if year is None:
        return UNDATED
    for label, first, last in YEAR_BANDS:
        if first <= year <= last:
            return label
    return UNDATED


def summarize_availability(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Shares weighted by population (the share of people) and unweighted (of block groups)."""
    people = sum(int(r["population"]) for r in rows)
    covered = [r for r in rows if int(r["projects"]) > 0]
    bands: Counter[str] = Counter()
    for r in rows:
        bands[year_band(int(r["projects"]), r["year"])] += int(r["population"])
    states: dict[str, dict[str, int]] = {}
    for r in rows:
        s = states.setdefault(str(r["state"]), {"population": 0, "covered": 0, "groups": 0})
        s["population"] += int(r["population"])
        s["groups"] += 1
        if int(r["projects"]) > 0:
            s["covered"] += int(r["population"])
    order = [label for label, _, _ in YEAR_BANDS] + [UNDATED, NO_PROJECT]
    by_suffix: Counter[str] = Counter()
    changed = 0
    years_newer: list[tuple[int, int]] = []
    for r in rows:
        by_suffix[year_band(int(r["projects"]), r.get("year_by_suffix"))] += int(r["population"])
        if r.get("newest_by_suffix") != r["newest"]:
            changed += int(r["population"])
            if r["year"] is not None and r.get("year_by_suffix") is not None:
                years_newer.append(
                    (int(r["year_by_suffix"]) - int(r["year"]), int(r["population"]))
                )
    pixels: Counter[int] = Counter()
    for r in rows:
        pixels[int(r.get("pixel_class", 3))] += int(r["population"])
    everything = sum(
        int(r["population"])
        for r in rows
        if int(r["projects"]) > 0 and r.get("parcel_layer") and int(r.get("pixel_class", 3)) == 0
    )
    return {
        "others": {
            "parcel_layer_share": _share(
                sum(int(r["population"]) for r in rows if r.get("parcel_layer")), people
            ),
            "pixels": [
                {"class": PIXEL_CLASSES[k], "share": _share(pixels[k], people)}
                for k in range(len(PIXEL_CLASSES))
            ],
            "all_three_share": _share(everything, people),
        },
        "suffix": {
            "changed_share": _share(changed, people),
            "years_newer_median": _weighted_median(years_newer),
            "bands": [
                {"band": b, "population": by_suffix[b], "share": _share(by_suffix[b], people)}
                for b in order
            ],
        },
        "block_groups": len(rows),
        "population": people,
        "population_share": _share(sum(int(r["population"]) for r in covered), people),
        "block_group_share": _share(len(covered), len(rows)),
        "bands": [
            {"band": b, "population": bands[b], "share": _share(bands[b], people)} for b in order
        ],
        "states": sorted(
            (
                {
                    "state": STATES.get(code, code),
                    "block_groups": s["groups"],
                    "population": s["population"],
                    "share": _share(s["covered"], s["population"]),
                }
                for code, s in states.items()
            ),
            key=lambda s: (s["share"], s["state"]),
        ),
    }


def _share(part: float, whole: float) -> float:
    return part / whole if whole > 0 else 0.0


def _weighted_median(pairs: Sequence[tuple[int, int]]) -> int | None:
    """The value at half the total weight of (value, weight) pairs."""
    total = sum(w for _, w in pairs)
    if total <= 0:
        return None
    seen = 0
    for value, weight in sorted(pairs):
        seen += weight
        if 2 * seen >= total:
            return value
    return None


# ------------------------------------------------------------------ the house at a point


def outer_rings(geometry: Mapping[str, Any] | None) -> list[list[LonLat]]:
    """The outer ring of every part of a GeoJSON polygon or multipolygon, open (the closing
    point dropped)."""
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
        if len(ring) > 1 and ring[0] == ring[-1]:
            ring = ring[:-1]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def ground_m(a: LonLat, b: LonLat) -> float:
    """The ground distance between two nearby lon/lat points."""
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    east = math.radians(b[0] - a[0]) * 6_371_008.8 * k
    north = math.radians(b[1] - a[1]) * 6_371_008.8
    return math.hypot(east, north)


def pick_house(features: Iterable[Mapping[str, Any]], at: LonLat) -> dict[str, Any] | None:
    """The residential footprint of at least :data:`MIN_HOUSE_M2` whose centre is nearest
    ``at`` (ties to the larger), or ``None``."""
    best: tuple[float, float, dict[str, Any]] | None = None
    for feature in features:
        props = feature.get("properties")
        if not isinstance(props, Mapping) or props.get("OCC_CLS") != RESIDENTIAL:
            continue
        for ring in outer_rings(feature.get("geometry")):
            area = ellipsoid_area_m2([ring])
            if area < MIN_HOUSE_M2:
                continue
            distance = ground_m(at, st.centroid(ring))
            if best is None or (distance, -area) < (best[0], -best[1]):
                best = (
                    distance,
                    area,
                    {
                        "ring": [list(p) for p in ring],
                        "area_m2": round(area, 1),
                        "distance_m": round(distance, 1),
                        "occupancy": props.get("PRIM_OCC"),
                        "height_m": props.get("HEIGHT"),
                        "footprint_source": props.get("SOURCE"),
                        "image_date": props.get("IMAGE_DATE"),
                    },
                )
    return None if best is None else best[2]


async def structures_near(
    client: PoliteClient, at: LonLat, radius_m: float, *, residential: bool
) -> list[dict[str, Any]]:
    """The USA Structures footprints within ``radius_m`` of the point."""
    params: dict[str, str | int | float] = {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": STRUCTURES_FIELDS,
        "outSR": "4326",
        "f": "geojson",
    }
    if residential:
        params["where"] = f"OCC_CLS = '{RESIDENTIAL}'"
    data = (await client.get(STRUCTURES_URL, params)).json()
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise SourceError(
            E.GEO_SOURCE_BAD_RESPONSE,
            "the structures layer answered without features",
            url=STRUCTURES_URL,
        )
    return [f for f in features if isinstance(f, dict)]


async def nearest_house(client: PoliteClient, at: LonLat) -> dict[str, Any] | None:
    """:func:`pick_house` at the smallest of :data:`HOUSE_RADII_M` that has one."""
    for radius in HOUSE_RADII_M:
        found = pick_house(await structures_near(client, at, radius, residential=True), at)
        if found is not None:
            return {**found, "radius_m": radius}
    return None


# ------------------------------------------------------------------ one house, scored


def mercator_box(box_lonlat: Sequence[float]) -> tuple[float, float, float, float]:
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    return (x0, y0, x1, y1)


def _overlap(
    roof: Sequence[Sequence[float]], ring: Sequence[Sequence[float]], pin: LonLat
) -> float:
    return oe.iou(oe.local_ring(roof, pin[0], pin[1]), oe.local_ring(ring, pin[0], pin[1]))


def score_house(
    points: shell.ShellPoints,
    pin: LonLat,
    box_lonlat: Sequence[float],
    footprint: Sequence[Sequence[float]],
    *,
    project: str | None = None,
) -> dict[str, Any]:
    """What the product makes of one house's points: the lidar summary's building, the shell,
    the rows :func:`basis.domain.measure_drafts.exterior_drafts` drafts from it, and the roof
    outline's overlap with the federal footprint (as the tiles place it, and moved onto the
    pin's datum as ``GEO_LIDAR_DATUM=nad83`` moves it). Pure: no I/O."""
    lon, lat = pin
    box = mercator_box(box_lonlat)
    k = math.cos(math.radians(lat))
    area = (box[2] - box[0]) * (box[3] - box[1]) * k * k
    count = int(points.x.size)
    summary = lidar.measure_drawn(
        lidar.Points(points.x, points.y, points.z, points.cls), lon, lat, box
    )[2]
    started = time.perf_counter()
    drafted = shell.derive(points, lon, lat, box)
    seconds = time.perf_counter() - started
    stored = shell.as_record(drafted)
    year = None if project is None else lidar.project_year(project)
    drafts, skipped = md.exterior_drafts(md.ShellSource("coverage", project, year, stored), {}, {})
    labels = [label for label in LABELS if label in drafts]
    refused_building = any(part == "building" for part, _, _ in drafted.refusals)
    if len(labels) == len(LABELS):
        outcome = "drafted"
    elif labels:
        outcome = "partial"
    else:
        outcome = "refused"
    out: dict[str, Any] = {
        "outcome": outcome,
        "labels": labels,
        "skipped": {label: skipped[label] for label in LABELS if label in skipped},
        "shell_code": drafted.code,
        "refusals": [{"part": p, "code": c, "reason": r} for p, c, r in drafted.refusals],
        "refused_building": refused_building,
        "classification": drafted.classification,
        "points": count,
        "density_per_m2": round(count / area, 2) if area > 0 else 0.0,
        "building_class_points": int((points.cls == lidar.BUILDING).sum()),
        "ground_class_points": int((points.cls == lidar.GROUND).sum()),
        "summary_building": summary is not None,
        "summary_reaches_box_edge": bool(summary is not None and summary.reaches_box_edge),
        "reaches_box_edge": drafted.reaches_box_edge,
        "canopy_share": drafted.canopy_share,
        "pin_to_building_m": round(drafted.distance_m, 2),
        "roof_plan_m2": drafted.roof_plan_m2,
        "eave_main_m": drafted.eave_main_m,
        "derive_seconds": round(seconds, 3),
        "quantities": {
            label: f"{drafts[label].record['quantity']} {drafts[label].record['unit']}"
            for label in labels
        },
    }
    if len(drafted.roof_outline_lonlat) >= 3 and len(footprint) >= 3:
        out["iou"] = round(_overlap(drafted.roof_outline_lonlat, footprint, pin), 4)
        federal = ellipsoid_area_m2([[(float(p[0]), float(p[1])) for p in footprint]])
        if drafted.roof_plan_m2 is not None and federal > 0:
            out["area_ratio"] = round(drafted.roof_plan_m2 / federal, 3)
        shift = datum.lidar_shift_m(lat, lon)
        out["datum_shift_m"] = [round(shift[0], 3), round(shift[1], 3)]
        moved = shell.derive(points, lon, lat, box, shift_m=shift)
        if len(moved.roof_outline_lonlat) >= 3:
            out["iou_datum"] = round(_overlap(moved.roof_outline_lonlat, footprint, pin), 4)
    return out


# ------------------------------------------------------------------ the houses stage


def _write(path: Path, doc: Any) -> None:
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


async def run_house(
    client: PoliteClient, index: ProjectIndex, folder: Path, group: BlockGroup
) -> dict[str, Any]:
    """One draw, start to end; everything it learned is written in ``folder``."""
    centre = (group.lon, group.lat)
    result: dict[str, Any] = {
        "geoid": group.geoid,
        "state": STATES.get(group.state, group.state),
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    started = time.monotonic()
    before = client.requests
    try:
        house = await nearest_house(client, centre)
    except SourceError as exc:
        return {**result, "outcome": "house_source_failed", "code": exc.code, "detail": exc.detail}
    if house is None:
        return {**result, "outcome": "no_house"}
    ring = [(float(p[0]), float(p[1])) for p in house["ring"]]
    pin = interior_point(ring)
    box = lidar.box_around(pin[0], pin[1], LIDAR_NO_PARCEL_HALF_M)
    ranked = index.ranked(pin[0], pin[1])
    _write(folder / "house.json", {**house, "pin": list(pin), "box_lonlat": list(box)})
    result.update(
        occupancy=house["occupancy"],
        footprint_m2=house["area_m2"],
        house_radius_m=house["radius_m"],
        projects=len(ranked),
        house_seconds=round(time.monotonic() - started, 2),
        house_requests=client.requests - before,
    )
    started = time.monotonic()
    before = client.requests
    try:
        read = await shell.read_points(client, pin[0], pin[1], box, max_nodes=MAX_NODES)
    except SourceError as exc:
        return {**result, "outcome": "lidar_failed", "code": exc.code, "detail": exc.detail}
    result.update(
        lidar_seconds=round(time.monotonic() - started, 2),
        lidar_requests=client.requests - before,
    )
    if read is None:
        return {**result, "outcome": "no_points" if ranked else "no_project"}
    measure_points.save_points(folder, read)
    _write(
        folder / "points.json",
        {
            "project": read.project,
            "ept_url": read.ept_url,
            "nodes": read.nodes,
            "bytes": read.bytes,
            "skipped": list(read.skipped),
            "points": int(read.points.x.size),
            "box_lonlat": list(box),
        },
    )
    result.update(
        project=read.project,
        year=lidar.project_year(read.project),
        skipped_projects=len(read.skipped),
        nodes=read.nodes,
        bytes=read.bytes,
    )
    scored = await asyncio.to_thread(score_house, read.points, pin, box, ring, project=read.project)
    return {**result, **scored}


async def run_houses(args: argparse.Namespace) -> int:
    groups = read_block_groups(args.block_groups)
    picks = draw(groups, args.n, args.seed)
    folder: Path = args.out / "houses"
    folder.mkdir(parents=True, exist_ok=True)
    _write(
        args.out / "draws.json",
        {"seed": args.seed, "n": args.n, "geoids": [groups[i].geoid for i in picks]},
    )
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        index = ProjectIndex(await lidar.load_index(client))
        for k, pick in enumerate(picks):
            sub = folder / f"h{k:03d}"
            done = sub / "result.json"
            if done.is_file():
                kept = _read(done)
                if not (args.retry_failed and kept.get("code") in TRANSIENT):
                    continue
            sub.mkdir(parents=True, exist_ok=True)
            result = await run_house(client, index, sub, groups[pick])
            _write(done, {"draw": k, **result})
            print(json.dumps({"draw": k, "state": result["state"], "outcome": result["outcome"]}))
            sys.stdout.flush()
    finally:
        await client.aclose()
    return 0


def rescore(out: Path) -> int:
    """Score every cached house again (after a change to the shell or the drafts); the number
    scored."""
    count = 0
    for done in sorted((out / "houses").glob("h*/result.json")):
        sub = done.parent
        if not (sub / "points.npz").is_file():
            continue
        kept, house, meta = _read(done), _read(sub / "house.json"), _read(sub / "points.json")
        ring = [(float(p[0]), float(p[1])) for p in house["ring"]]
        scored = score_house(
            measure_points.load_points(sub),
            (float(house["pin"][0]), float(house["pin"][1])),
            meta["box_lonlat"],
            ring,
            project=meta.get("project"),
        )
        _write(done, {**kept, **scored})
        count += 1
    return count


async def run_newer(args: argparse.Namespace) -> int:
    """Every house whose reading :func:`suffix_year` would change, read again that way."""
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        index = ProjectIndex(await lidar.load_index(client))
        for done in sorted((args.out / "houses").glob("h*/result.json")):
            sub = done.parent
            kept = _read(done)
            if not (sub / "house.json").is_file() or (sub / "newer.json").is_file():
                continue
            if kept["outcome"] == "lidar_failed":
                continue
            house = _read(sub / "house.json")
            pin = (float(house["pin"][0]), float(house["pin"][1]))
            box = tuple(float(v) for v in house["box_lonlat"])
            first = [_name(f) for f in index.ranked(*pin)[: shell.MAX_PROJECTS]]
            with ranking(suffix_year):
                other = [_name(f) for f in index.ranked(*pin)[: shell.MAX_PROJECTS]]
            if other == first or (kept.get("project") and other[0] == kept["project"]):
                continue
            started = time.monotonic()
            try:
                with ranking(suffix_year):
                    read = await shell.read_points(
                        client,
                        pin[0],
                        pin[1],
                        (box[0], box[1], box[2], box[3]),
                        max_nodes=MAX_NODES,
                    )
            except SourceError as exc:
                result: dict[str, Any] = {"outcome": "lidar_failed", "code": exc.code}
            else:
                if read is None:
                    result = {"outcome": "no_points"}
                else:
                    folder = sub / "newer"
                    folder.mkdir(exist_ok=True)
                    measure_points.save_points(folder, read)
                    _write(
                        folder / "points.json",
                        {"project": read.project, "box_lonlat": list(box), "bytes": read.bytes},
                    )
                    ring = [(float(p[0]), float(p[1])) for p in house["ring"]]
                    scored = await asyncio.to_thread(
                        score_house, read.points, pin, box, ring, project=read.project
                    )
                    result = {
                        "project": read.project,
                        "year": suffix_year(read.project),
                        "nodes": read.nodes,
                        "bytes": read.bytes,
                        "lidar_seconds": round(time.monotonic() - started, 2),
                        **scored,
                    }
            _write(sub / "newer.json", result)
            print(
                json.dumps(
                    {
                        "house": sub.name,
                        "was": [kept.get("project"), kept["outcome"]],
                        "now": [result.get("project"), result["outcome"]],
                    }
                )
            )
            sys.stdout.flush()
    finally:
        await client.aclose()
    return 0


def summarize_newer(pairs: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]]) -> dict[str, Any]:
    """The same houses read the product's way (``was``) and by :func:`suffix_year` (``now``)."""

    def side(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        n = len(rows)
        read = [r for r in rows if "points" in r]
        return {
            "drafted_all": _proportion(sum(r["outcome"] == "drafted" for r in rows), n),
            "drafted_any": _proportion(
                sum(r["outcome"] in ("drafted", "partial") for r in rows), n
            ),
            "classified": _proportion(sum(int(r["building_class_points"]) > 0 for r in read), n),
            "density": _spread([float(r["density_per_m2"]) for r in read]),
            "year": _spread([float(r["year"]) for r in read if r.get("year") is not None]),
            "iou": _spread_low([float(r["iou"]) for r in read if "iou" in r]),
        }

    both = [(a, b) for a, b in pairs if "iou" in a and "iou" in b]
    return {
        "houses": len(pairs),
        "was": side([a for a, _ in pairs]),
        "now": side([b for _, b in pairs]),
        "iou_paired": oe.paired(
            [float(a["iou"]) for a, _ in both], [float(b["iou"]) for _, b in both]
        )
        if len(both) > 1
        else None,
        "iou_houses": len(both),
    }


# ------------------------------------------------------------------ the summary


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """The Wilson score interval of a proportion (95 % by default)."""
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    # At none or all the bound is exactly 0 or 1; the arithmetic lands a rounding step off it.
    low = 0.0 if k <= 0 else max(0.0, centre - half)
    high = 1.0 if k >= n else min(1.0, centre + half)
    return (low, high)


def _proportion(k: int, n: int) -> dict[str, Any]:
    low, high = wilson(k, n)
    return {"k": k, "n": n, "share": _share(k, n), "low": low, "high": high}


#: Roof points per square metre of the area read is not the pulse density of the survey, but
#: it orders the projects the same way; the bands are the 3DEP quality levels' densities.
DENSITY_BANDS: Final[tuple[tuple[str, float, float], ...]] = (
    ("under 2 points a m2", 0.0, 2.0),
    ("2 to under 8", 2.0, 8.0),
    ("8 or more", 8.0, math.inf),
)


def density_band(density: float) -> str:
    for label, low, high in DENSITY_BANDS:
        if low <= density < high:
            return label
    return DENSITY_BANDS[-1][0]


def _spread(values: Sequence[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": statistics.median(ordered),
        "p90": ordered[min(len(ordered) - 1, math.ceil(0.9 * len(ordered)) - 1)],
        "worst": ordered[-1],
    }


def _by(
    rows: Sequence[Mapping[str, Any]], key: str, order: Sequence[str] = ()
) -> list[dict[str, Any]]:
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        groups.setdefault(str(r[key]), []).append(r)
    names = [n for n in order if n in groups] + sorted(n for n in groups if n not in order)
    return [
        {
            "group": name,
            "houses": len(groups[name]),
            "drafted_all": _proportion(
                sum(r["outcome"] == "drafted" for r in groups[name]), len(groups[name])
            ),
            "drafted_any": _proportion(
                sum(r["outcome"] in ("drafted", "partial") for r in groups[name]),
                len(groups[name]),
            ),
        }
        for name in names
    ]


def summarize_houses(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Every proportion is over the houses asked (a draw with no residential building within
    reach, or whose network call failed, is left out and counted beside it)."""
    left_out = Counter(
        str(r["outcome"])
        for r in results
        if r["outcome"] in ("no_house", "house_source_failed") or r.get("code") in TRANSIENT
    )
    asked = [
        r
        for r in results
        if r["outcome"] not in ("no_house", "house_source_failed")
        and r.get("code") not in TRANSIENT
    ]
    n = len(asked)
    outcomes = Counter(str(r["outcome"]) for r in asked)
    read = [r for r in asked if "points" in r]
    banded = [
        {
            **r,
            "density": density_band(float(r["density_per_m2"])),
            "years": year_band(1, r.get("year")),
            "class": "the project classified buildings"
            if int(r["building_class_points"]) > 0
            else "no building class in the area read",
        }
        for r in read
    ]
    compared = [r for r in read if "iou" in r]
    same = [r for r in compared if float(r["iou"]) >= SAME_BUILDING_IOU]
    both = [r for r in compared if "iou_datum" in r]
    sized = [r for r in read if "area_ratio" in r and r["outcome"] in ("drafted", "partial")]
    low, high = AREA_AGREES
    codes: Counter[str] = Counter()
    for r in asked:
        if r["outcome"] == "lidar_failed":
            codes[f"{r.get('code')} (reading the tiles)"] += 1
        for refusal in r.get("refusals") or []:
            codes[f"{refusal['code']} ({refusal['part']})"] += 1
    return {
        "draws": len(results),
        "left_out": dict(left_out),
        "houses": n,
        "outcomes": [
            {"outcome": o, **_proportion(outcomes[o], n), "what_happens": WHAT_HAPPENS[o]}
            for o in WHAT_HAPPENS
        ],
        "any_draft": _proportion(outcomes["drafted"] + outcomes["partial"], n),
        "labels": [
            {"label": label, **_proportion(sum(label in (r.get("labels") or []) for r in asked), n)}
            for label in LABELS
        ],
        "summary_building": _proportion(sum(bool(r.get("summary_building")) for r in asked), n),
        "codes": dict(codes.most_common()),
        "by_density": _by(banded, "density", [b[0] for b in DENSITY_BANDS]),
        "by_year": _by(banded, "years", [b[0] for b in YEAR_BANDS] + [UNDATED]),
        "by_class": _by(banded, "class"),
        "by_occupancy": _by(
            [{**r, "occupancy": r.get("occupancy") or "not stated"} for r in asked], "occupancy"
        ),
        "by_state": _by(asked, "state"),
        "footprint": {
            "compared": len(compared),
            "same_building": _proportion(len(same), len(compared)),
            "iou": _spread_low([float(r["iou"]) for r in compared]),
            "iou_same_building": _spread_low([float(r["iou"]) for r in same]),
            "datum": oe.paired(
                [float(r["iou"]) for r in both], [float(r["iou_datum"]) for r in both]
            )
            if len(both) > 1
            else None,
            "datum_houses": len(both),
            "sized": len(sized),
            "area_agrees": _proportion(
                sum(low <= float(r["area_ratio"]) <= high for r in sized), len(sized)
            ),
            "much_larger": _proportion(
                sum(float(r["area_ratio"]) > high for r in sized), len(sized)
            ),
            "much_smaller": _proportion(
                sum(float(r["area_ratio"]) < low for r in sized), len(sized)
            ),
        },
        "cost": {
            "lidar_seconds": _spread([float(r["lidar_seconds"]) for r in read]),
            "megabytes": _spread([float(r["bytes"]) / 1e6 for r in read]),
            "tiles": _spread([float(r["nodes"]) for r in read]),
            "derive_seconds": _spread([float(r["derive_seconds"]) for r in read]),
            "second_project_read": sum(int(r.get("skipped_projects") or 0) > 0 for r in read),
        },
    }


def _spread_low(values: Sequence[float]) -> dict[str, float] | None:
    """As :func:`_spread`, for a score where low is bad: the mean, median, 10th percentile and
    the lowest."""
    if not values:
        return None
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "mean": statistics.fmean(ordered),
        "median": statistics.median(ordered),
        "p10": ordered[max(0, math.floor(0.1 * len(ordered)))],
        "worst": ordered[0],
    }


# ------------------------------------------------------------------ calibration


async def run_calibrate(args: argparse.Namespace) -> int:
    """The federal footprint against the county's roof outline on the Fairfax houses."""
    cases, _ = oe.fairfax_cases(args.fairfax, args.fairfax_truth)
    wanted = {c.id: c for c in cases}
    rows: list[dict[str, Any]] = []
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        for parcel in st.load_all(args.fairfax_truth):
            case = wanted.get(parcel.id)
            found = house_outline(parcel, args.fairfax / parcel.id)
            if case is None or found is None:
                continue
            pin = interior_point(found[1])
            features = await structures_near(client, pin, CALIBRATE_RADIUS_M, residential=False)
            rings = [r for f in features for r in outer_rings(f.get("geometry"))]
            holding = [r for r in rings if st.inside(pin, r)]
            row: dict[str, Any] = {"id": parcel.id, "footprints": len(rings)}
            if holding:
                ring = max(holding, key=lambda r: ellipsoid_area_m2([r]))
                local = oe.local_ring(ring, pin[0], pin[1])
                row["iou"] = round(oe.iou(local, case.truth), 4)
                row["area_pct"] = round(
                    100 * (abs(ol.signed_area(local)) / abs(ol.signed_area(case.truth)) - 1), 1
                )
            rows.append(row)
            print(json.dumps(row))
    finally:
        await client.aclose()
    _write(args.out / "calibrate.json", {"houses": rows})
    return 0


def summarize_calibration(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if "iou" in r]
    return {
        "houses": len(rows),
        "with_footprint": len(scored),
        "iou": _spread_low([float(r["iou"]) for r in scored]),
        "same_building": _proportion(
            sum(float(r["iou"]) >= SAME_BUILDING_IOU for r in scored), len(scored)
        ),
        "area_abs_pct": statistics.fmean(abs(float(r["area_pct"])) for r in scored)
        if scored
        else None,
    }


# ------------------------------------------------------------------ the report


def _pct(p: Mapping[str, Any] | None) -> str:
    if p is None or not p["n"]:
        return ""
    interval = f"{100 * p['low']:.0f} to {100 * p['high']:.0f}"
    return f"{p['k']} of {p['n']} ({100 * p['share']:.0f} %, {interval})"


def _median(s: Mapping[str, Any] | None) -> str:
    return "" if s is None else f"{s['median']:.2f}"


def _table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    return [*out, ""]


def _groups(title: str, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    return _table(
        [title, "Houses", "All three rows drafted (95 %)", "At least one row drafted (95 %)"],
        (
            [r["group"], str(r["houses"]), _pct(r["drafted_all"]), _pct(r["drafted_any"])]
            for r in rows
        ),
    )


def markdown(doc: Mapping[str, Any]) -> str:
    lines: list[str] = ["# Lidar coverage", ""]
    av = doc.get("availability")
    if av:
        lines += [
            "## Where the index lists a project (no tile read)",
            "",
            f"{av['block_groups']:,} block groups, {av['population']:,} people. A project's "
            f"outline holds the centre of population of {100 * av['block_group_share']:.2f} % of "
            f"the block groups, where {100 * av['population_share']:.2f} % of the people live.",
            "",
            *_table(
                ["Newest project at the point", "People", "Share of people"],
                (
                    [b["band"], f"{b['population']:,}", f"{100 * b['share']:.1f} %"]
                    for b in av["bands"]
                ),
            ),
            *(
                [
                    f"Reading the two-digit year at the end of the newer names would change "
                    f"the project read first for {100 * av['suffix']['changed_share']:.1f} % of "
                    f"the people"
                    + (
                        f", to one a median {av['suffix']['years_newer_median']} years newer"
                        if av["suffix"]["years_newer_median"] is not None
                        else ""
                    )
                    + "; by that reading the newest project is: "
                    + "; ".join(
                        f"{b['band']} {100 * b['share']:.1f} %" for b in av["suffix"]["bands"]
                    )
                    + ".",
                    "",
                ]
                if av.get("suffix")
                else []
            ),
            *(
                [
                    f"The registry's other sources, at most: an open parcel layer for "
                    f"{100 * av['others']['parcel_layer_share']:.1f} % of the people; the best "
                    f"government photograph is "
                    + "; ".join(
                        f"{c['class']} {100 * c['share']:.1f} %" for c in av["others"]["pixels"]
                    )
                    + f". A lidar project, a parcel layer and a sharp photograph together: "
                    f"{100 * av['others']['all_three_share']:.1f} %.",
                    "",
                ]
                if av.get("others")
                else []
            ),
            *_table(
                ["Lowest ten states", "Block groups", "People", "Share of people with a project"],
                (
                    [
                        s["state"],
                        f"{s['block_groups']:,}",
                        f"{s['population']:,}",
                        f"{100 * s['share']:.1f} %",
                    ]
                    for s in av["states"][:10]
                ),
            ),
        ]
    hs = doc.get("houses")
    if hs and hs["houses"]:
        lines += [
            "## Houses read",
            "",
            f"{hs['draws']} draws; {hs['houses']} houses asked; "
            f"left out: {hs['left_out'] or 'none'}.",
            "",
            *_table(
                ["Outcome", "Houses (share, 95 %)", "What the product does"],
                ([o["outcome"], _pct(o), o["what_happens"]] for o in hs["outcomes"]),
            ),
            f"At least one row drafted: {_pct(hs['any_draft'])}. The lidar summary (on by default) "
            f"finds a building: {_pct(hs['summary_building'])}.",
            "",
            *_table(
                ["Row", "Drafted (share, 95 %)"], ([r["label"], _pct(r)] for r in hs["labels"])
            ),
            *_table(["Code (part)", "Houses"], ([c, str(k)] for c, k in hs["codes"].items())),
            *_groups("Points a m2 of the area read", hs["by_density"]),
            *_groups("Year of the project read", hs["by_year"]),
            *_groups("Building class", hs["by_class"]),
            *_groups("Occupancy (USA Structures)", hs["by_occupancy"]),
        ]
        fp, cost = hs["footprint"], hs["cost"]
        iou = fp["iou"]
        if iou:
            lines += [
                "## The drafted roof against the federal footprint",
                "",
                f"{fp['compared']} outlines compared. The same building (overlap of "
                f"{SAME_BUILDING_IOU:g} or more): {_pct(fp['same_building'])}. Overlap mean "
                f"{iou['mean']:.3f}, median {iou['median']:.3f}, 10th percentile {iou['p10']:.3f}, "
                f"lowest {iou['worst']:.3f}.",
                "",
            ]
        if fp["sized"]:
            lines += [
                f"Of the {fp['sized']} houses with a drafted row, the roof drawn is between "
                f"{AREA_AGREES[0]:g} and {AREA_AGREES[1]:g} times the federal footprint's area on "
                f"{_pct(fp['area_agrees'])}, more than {AREA_AGREES[1]:g} times it on "
                f"{_pct(fp['much_larger'])} and under {AREA_AGREES[0]:g} of it on "
                f"{_pct(fp['much_smaller'])}.",
                "",
            ]
        if fp["datum"]:
            d = fp["datum"]
            lines += [
                f"Moved onto the pin's datum ({fp['datum_houses']} houses): overlap changes by "
                f"{d['mean']:+.3f} (95 % +-{d['ci95']:.3f}).",
                "",
            ]
        lines += _table(
            ["A house", "Median", "90th percentile", "Worst"],
            (
                [name, f"{s['median']:.2f}", f"{s['p90']:.2f}", f"{s['worst']:.2f}"]
                for name, s in (
                    ("Seconds to read the tiles", cost["lidar_seconds"]),
                    ("Megabytes read", cost["megabytes"]),
                    ("Tiles read", cost["tiles"]),
                    ("Seconds to derive the shell", cost["derive_seconds"]),
                )
                if s
            ),
        )
        lines += [f"A second project had to be read on {cost['second_project_read']} houses.", ""]
    nw = doc.get("newer")
    if nw:
        lines += [
            "## The same houses read from the newer project (a candidate)",
            "",
            f"{nw['houses']} of the {nw['of_houses']} houses asked would be read from another "
            f"project.",
            "",
            *_table(
                ["", "As the product ranks", "Ranked by the name's two-digit year"],
                (
                    [name, cell(nw["was"][key]), cell(nw["now"][key])]
                    for name, key, cell in (
                        ("All three rows drafted", "drafted_all", _pct),
                        ("At least one row drafted", "drafted_any", _pct),
                        ("The project classified buildings", "classified", _pct),
                        ("Points a m2, median", "density", _median),
                        ("Year, median", "year", _median),
                        ("Overlap with the federal footprint, median", "iou", _median),
                    )
                ),
            ),
        ]
        if nw["iou_paired"]:
            d = nw["iou_paired"]
            lines += [
                f"Overlap, paired on {nw['iou_houses']} houses: {d['mean']:+.3f} "
                f"(95 % +-{d['ci95']:.3f}).",
                "",
            ]
    cal = doc.get("calibration")
    if cal and cal["iou"]:
        lines += [
            "## The federal footprint against a county's own outlines (Fairfax)",
            "",
            f"{cal['with_footprint']} of {cal['houses']} houses have a footprint over the pin. "
            f"Overlap with the county's outline: mean {cal['iou']['mean']:.3f}, median "
            f"{cal['iou']['median']:.3f}, lowest {cal['iou']['worst']:.3f}; the same building on "
            f"{_pct(cal['same_building'])}; area off by {cal['area_abs_pct']:.1f} % on average.",
            "",
        ]
    return "\n".join(lines)


# ------------------------------------------------------------------ the fixes stage

#: The setups ``fixes`` scores: the name, GEO_SHELL_PIECES, MEASURE_DRAFTS_CUT_ROOF.
FIX_SETUPS: Final[tuple[tuple[str, shell.Pieces, md.CutRoof], ...]] = (
    ("today", "all", "draft"),
    ("one piece", "one", "draft"),
    ("no cut roof", "all", "refuse"),
    ("both", "one", "refuse"),
)
#: The drawn outline within this of the roof's cells is the same roof (section 130.4: every
#: shell in one piece measured 0.94 to 1.055).
OUTLINE_MATCH: Final = (0.9, 1.1)


def outcome_of(labels: Sequence[str]) -> str:
    return "drafted" if len(labels) == len(LABELS) else "partial" if labels else "refused"


def score_fix(
    drafted: shell.Shell,
    pin: LonLat,
    footprint: Sequence[Sequence[float]],
    *,
    project: str | None,
    cut_roof: md.CutRoof,
) -> dict[str, Any]:
    """One derived shell under one drafting setting: the rows drafted and their quantities,
    the area of the outline drawn and of the roof's cells, and the outline's overlap with the
    federal footprint. Pure."""
    year = None if project is None else lidar.project_year(project)
    source = md.ShellSource("coverage", project, year, shell.as_record(drafted))
    drafts, skipped = md.exterior_drafts(source, {}, {}, cut_roof=cut_roof)
    labels = [label for label in LABELS if label in drafts]
    out: dict[str, Any] = {
        "outcome": outcome_of(labels),
        "labels": labels,
        "skipped": {label: skipped[label] for label in LABELS if label in skipped},
        "shell_code": drafted.code,
        "reaches_box_edge": drafted.reaches_box_edge,
        "roof_plan_m2": drafted.roof_plan_m2,
        "quantities": {
            label: f"{drafts[label].record['quantity']} {drafts[label].record['unit']}"
            for label in labels
        },
    }
    if len(drafted.roof_outline_m) >= 3:
        out["roof_outline_m2"] = round(abs(shell.ring_area(drafted.roof_outline_m)), 2)
    if len(drafted.roof_outline_lonlat) >= 3 and len(footprint) >= 3:
        out["iou"] = round(_overlap(drafted.roof_outline_lonlat, footprint, pin), 4)
    return out


def score_fixes(
    points: shell.ShellPoints,
    pin: LonLat,
    box_lonlat: Sequence[float],
    footprint: Sequence[Sequence[float]],
    *,
    project: str | None = None,
) -> dict[str, dict[str, Any]]:
    """One house under every setup of :data:`FIX_SETUPS` (the shell is derived once per
    ``pieces`` value)."""
    box = mercator_box(box_lonlat)
    shells: dict[str, shell.Shell] = {}
    out: dict[str, dict[str, Any]] = {}
    for name, pieces, cut_roof in FIX_SETUPS:
        if pieces not in shells:
            shells[pieces] = shell.derive(points, pin[0], pin[1], box, pieces=pieces)
        out[name] = score_fix(shells[pieces], pin, footprint, project=project, cut_roof=cut_roof)
    return out


#: What ``today`` must repeat from a house's stored result.
SAME_AS_STORED: Final = ("outcome", "labels", "quantities", "roof_plan_m2", "iou", "shell_code")


def outline_matches(row: Mapping[str, Any]) -> bool | None:
    """Whether the outline drawn is the roof the cells are (``None``: nothing to compare)."""
    plan, drawn = row.get("roof_plan_m2"), row.get("roof_outline_m2")
    if not plan or drawn is None:
        return None
    return bool(OUTLINE_MATCH[0] <= float(drawn) / float(plan) <= OUTLINE_MATCH[1])


def summarize_fixes(
    houses: Mapping[str, Mapping[str, Mapping[str, Any]]],
    stored: Mapping[str, Mapping[str, Any]],
    readings: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """``houses``: every scored house's setups; ``stored``: every asked house's stored result
    (the ones with no points too: they are the same under every setup); ``readings``: a
    reader's ``fits`` / ``wrong`` / ``unclear`` per house, of today's draft."""
    names = [name for name, _, _ in FIX_SETUPS]
    unscored = Counter(str(r["outcome"]) for h, r in stored.items() if h not in houses)
    setups: dict[str, Any] = {}
    for name in names:
        rows = {h: by[name] for h, by in houses.items()}
        outcomes = Counter(r["outcome"] for r in rows.values()) + unscored
        any_draft = [h for h, r in rows.items() if r["labels"]]
        mismatched = sorted(h for h in any_draft if outline_matches(rows[h]) is False)
        changed = sorted(
            h
            for h, r in rows.items()
            if any(r.get(k) != houses[h]["today"].get(k) for k in ("labels", "quantities"))
        )
        entry: dict[str, Any] = {
            "outcomes": dict(sorted(outcomes.items())),
            "rows": {label: sum(label in r["labels"] for r in rows.values()) for label in LABELS},
            "houses_with_a_draft": len(any_draft),
            "outline_not_the_roof": mismatched,
            "changed_from_today": changed,
        }
        if readings is not None:
            still = sorted(h for h in any_draft if readings.get(h) == "wrong")
            lost = sorted(
                h
                for h, r in rows.items()
                if readings.get(h) == "fits" and r["labels"] != houses[h]["today"]["labels"]
            )
            entry["read_wrong_still_drafted"] = still
            entry["read_fits_and_changed"] = lost
        setups[name] = entry
    differs = sorted(
        h
        for h, by in houses.items()
        if h in stored and any(by["today"].get(k) != stored[h].get(k) for k in SAME_AS_STORED)
    )
    return {
        "asked": len(stored),
        "scored": len(houses),
        "today_differs_from_stored": differs,
        "setups": setups,
    }


def fixes_markdown(doc: Mapping[str, Any]) -> str:
    setups = doc["setups"]
    names = list(setups)
    kinds = sorted({k for name in names for k in setups[name]["outcomes"]})
    lines = [
        "# Lidar coverage: the two fixes, side by side (EVAL_REPORT 131)",
        "",
        f"{doc['scored']} houses with points scored under each setup, of {doc['asked']} asked. "
        f"The setup with both settings off differs from the stored result on "
        f"{len(doc['today_differs_from_stored'])} houses.",
        "",
        "Setups: today = GEO_SHELL_PIECES all, MEASURE_DRAFTS_CUT_ROOF draft; one piece = "
        "one, draft; no cut roof = all, refuse; both = one, refuse.",
        "",
    ]
    lines += _table(
        ["Setup", *kinds, "siding", "roof", "gutter", "outline is not the roof", "changed"],
        (
            [
                name,
                *(str(setups[name]["outcomes"].get(k, 0)) for k in kinds),
                *(str(setups[name]["rows"][label]) for label in LABELS),
                str(len(setups[name]["outline_not_the_roof"])),
                str(len(setups[name]["changed_from_today"])),
            ]
            for name in names
        ),
    )
    if "read_wrong_still_drafted" in setups[names[0]]:
        lines += _table(
            ["Setup", "drafts a reader called wrong, still drafted", "read as fitting, changed"],
            (
                [
                    name,
                    str(len(setups[name]["read_wrong_still_drafted"])),
                    str(len(setups[name]["read_fits_and_changed"])),
                ]
                for name in names
            ),
        )
    for name in names[1:]:
        lines.append(f"{name}: changed {', '.join(setups[name]['changed_from_today']) or 'none'}")
    return "\n".join(lines) + "\n"


def run_fixes(args: argparse.Namespace) -> int:
    out: Path = args.out
    source: Path = args.source if args.source is not None else out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    stored = {p.parent.name: _read(p) for p in sorted((source / "houses").glob("h*/result.json"))}
    houses: dict[str, dict[str, dict[str, Any]]] = {}
    for name in stored:
        sub = source / "houses" / name
        if not (sub / "points.npz").is_file():
            continue
        house, meta = _read(sub / "house.json"), _read(sub / "points.json")
        houses[name] = score_fixes(
            measure_points.load_points(sub),
            (float(house["pin"][0]), float(house["pin"][1])),
            meta["box_lonlat"],
            [(float(p[0]), float(p[1])) for p in house["ring"]],
            project=meta.get("project"),
        )
        both, today = houses[name]["both"], houses[name]["today"]
        rec.case(
            name,
            "passed" if both["labels"] else "failed",
            detail={"today": today["labels"], "both": both["labels"]},
        )
    readings: dict[str, str] | None = None
    if args.readings is not None:
        readings = {h: str(v["reading"]) for h, v in _read(args.readings)["houses"].items()}
    doc = summarize_fixes(houses, stored, readings)
    _write(out / "fixes.json", {"summary": doc, "houses": houses})
    text = fixes_markdown(doc)
    (out / "fixes.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": len(houses), "differs": len(doc["today_differs_from_stored"])})
    return 1 if doc["today_differs_from_stored"] else 0


def build_report(out: Path) -> dict[str, Any]:
    doc: dict[str, Any] = {}
    if (out / "availability.json").is_file():
        doc["availability"] = _read(out / "availability.json")["summary"]
    results = [_read(p) for p in sorted((out / "houses").glob("h*/result.json"))]
    if results:
        doc["houses"] = summarize_houses(results)
    if (out / "calibrate.json").is_file():
        doc["calibration"] = summarize_calibration(_read(out / "calibrate.json")["houses"])
    pairs = [
        (_read(p.parent / "result.json"), _read(p))
        for p in sorted((out / "houses").glob("h*/newer.json"))
    ]
    if pairs:
        asked = (doc.get("houses") or {}).get("houses", 0)
        doc["newer"] = {**summarize_newer(pairs), "of_houses": asked}
    return doc


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    if args.rescore:
        print(f"scored {rescore(args.out)} cached houses again")
    doc = build_report(args.out)
    for p in sorted((args.out / "houses").glob("h*/result.json")):
        result = _read(p)
        rec.case(
            p.parent.name,
            "passed" if result["outcome"] in ("drafted", "partial") else "failed",
            detail={"outcome": result["outcome"], "state": result.get("state")},
        )
    text = markdown(doc)
    (args.out / "lidar_coverage.md").write_text(text, encoding="utf-8")
    _write(args.out / "lidar_coverage.json", doc)
    print(text)
    rec.finish({"houses": (doc.get("houses") or {}).get("houses", 0)})
    return 0


async def run_availability(args: argparse.Namespace) -> int:
    groups = read_block_groups(args.block_groups)
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        index = ProjectIndex(await lidar.load_index(client))
    finally:
        await client.aclose()
    started = time.monotonic()
    rows = await asyncio.to_thread(availability, groups, index)
    summary = summarize_availability(rows)
    args.out.mkdir(parents=True, exist_ok=True)
    _write(
        args.out / "availability.json",
        {
            "projects_in_index": len(index),
            "seconds": round(time.monotonic() - started, 1),
            "summary": summary,
            "uncovered": [r for r in rows if r["projects"] == 0],
        },
    )
    print(markdown({"availability": summary}))
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    parser = argparse.ArgumentParser(prog="python -m evals.lidar_coverage")
    parser.add_argument(
        "stage", choices=("availability", "houses", "calibrate", "newer", "fixes", "report")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--block-groups", type=Path, help="CenPop2020_Mean_BG.txt")
    parser.add_argument("--n", type=int, default=200, help="houses to draw")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--interval-s", type=float, default=1.0)
    parser.add_argument(
        "--retry-failed", action="store_true", help="ask again after a network failure"
    )
    parser.add_argument("--rescore", action="store_true", help="score the cached houses again")
    parser.add_argument(
        "--readings", type=Path, help="fixes: a reader's fits / wrong / unclear per house (JSON)"
    )
    parser.add_argument(
        "--from",
        dest="source",
        type=Path,
        help="fixes: the run whose cached houses are scored (default: --out; a record written "
        "into a finished run's folder replaces that run's)",
    )
    parser.add_argument("--fairfax", type=Path, default=data / "site_truth/lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    args = parser.parse_args(argv)
    if args.stage in ("availability", "houses") and args.block_groups is None:
        parser.error("--block-groups is required for this stage")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "availability":
        return asyncio.run(run_availability(args))
    if args.stage == "houses":
        return asyncio.run(run_houses(args))
    if args.stage == "calibrate":
        args.out.mkdir(parents=True, exist_ok=True)
        return asyncio.run(run_calibrate(args))
    if args.stage == "newer":
        return asyncio.run(run_newer(args))
    if args.stage == "fixes":
        return run_fixes(args)
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
