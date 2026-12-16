"""Heights and the footprint of the building under the pin, from the federal 3DEP lidar
(public domain) as Entwine Point Tiles on AWS (EVAL_REPORT 101).

* **The project.** ``resources.geojson`` (the index the EPT bucket's maintainers publish, about
  2.5 MB compressed) lists every project with its outline; the newest project (the year in its
  name; a name without one ranks after every dated one) whose outline holds the pin is used.
  When that project has no point in the box (its outline in the index is coarser than its
  data), the next is read, up to ``MAX_PROJECTS`` (EVAL_REPORT 101.5). The index is cached in
  memory for ``INDEX_TTL``.
* **Only the tiles over the lot.** EPT is an octree: ``ept.json`` gives the cube, each
  ``ept-hierarchy/<key>.json`` the point counts of the nodes below it (``-1`` = a further
  hierarchy file). Points are spread over every depth, so every node whose box meets the query
  box is read, and no other. The query box is the parcel's outline plus 10 m (or 80 m around the
  pin without a parcel); 14 nodes over a lot of about an acre (EVAL_REPORT 101).
* **Reading.** LAZ through ``laspy`` with the ``lazrs`` backend, on a thread (decoding is CPU).
* **What is read off the points** (all horizontal distances in ground metres: the tiles are in
  EPSG:3857, so Mercator metres are multiplied by ``cos(lat)``):

  - density: points per square metre of the query box;
  - the building under the pin: the points classified building (ASPRS class 6) on a 0.5 m grid,
    closed once with a 3 x 3 square and hole-filled (a 0.5 m cell holds 0.85 points on average
    at 3.4 per m^2, so the closing bridges the empty roof cells); the connected part that holds
    the pin, else the nearest within ``BUILDING_SEARCH_M``. Its footprint is the cells' area:
    the roof's outline as flown, overhangs included, so it reads larger than a sketch's wall
    lines. EVAL_REPORT 101 chose the grid on synthetic rotated buildings of known area: at 3.4
    points per m^2 this reads 2 to 3 % under the true outline, a 1 m grid 4 to 8 % over, and
    the 0.5 m grid without the closing 13 to 18 % under (and fails below 2 per m^2);
  - ground: the median elevation of the ground points (class 2) within 2 to 15 m of that
    footprint;
  - roof peak: the 99th percentile of the building's points above ground (the percentile
    rejects a chimney or a stray bird return; the maximum is reported beside it); eave: the
    5th percentile (the lowest roof points are the eaves; on a gable roof rising 3 m the
    percentile reads about 0.15 m above them). A flat roof reads peak and eave alike;
  - the roof outline as a polygon (EVAL_REPORT 104.2): the building's cells' boundary traced
    along the cell edges into one closed ring (counter-clockwise, no closing point repeated),
    the straight runs merged to their corners, then simplified by Douglas-Peucker at
    ``OUTLINE_TOLERANCE_M``, one cell's diagonal (a stair-stepped wall becomes one edge; a
    rectangle keeps its four corners), and turned into lon/lat by the exact inverse of the cell
    mapping (ground metres over ``cos(lat)`` to Mercator, then :func:`from_mercator`). It is
    the roof as flown, overhangs included, not the walls. A simplification that would cross
    itself is not used: the unsimplified corners are.

Two settings change where and how the outline is drawn, and nothing else (EVAL_REPORT 129):

* ``GEO_LIDAR_DATUM=nad83`` (``shift_m``): the tiles carry NAD 83 numbers and the pin and
  every picture are on WGS 84 (:mod:`basis.geo.datum`). The pin is looked up where it is in
  the points' own frame and the outline is placed on WGS 84; the cells, the footprint and the
  heights are the same numbers (the building under the pin can differ where two stand within
  the difference, about a metre).
* ``GEO_LIDAR_OUTLINE=alpha`` (``outline``): the ring is the alpha shape of the building's
  points at :data:`ALPHA_SPACINGS` mean point spacings (:func:`basis.geo.outline.alpha_shape`;
  H. Edelsbrunner, D. Kirkpatrick and R. Seidel, 1983; the radius of 1.5 spacings is that of
  He, Zhang and Fraser, 2014), simplified at the same tolerance. The cells' outline is used
  where the alpha shape cannot be drawn or does not simplify to a simple ring. The footprint
  stays the cells' area.
"""

from __future__ import annotations

import asyncio
import io
import math
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

from basis.errors.codes import E
from basis.geo import source_dates
from basis.geo.geometry import from_mercator, point_in_geojson, to_mercator
from basis.geo.http import PoliteClient, SourceError

INDEX_URL: Final = (
    "https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/boundaries/resources.geojson"
)
INDEX_TTL: Final = 24 * 3600.0
GROUND: Final = 2
BUILDING: Final = 6
CELL_M: Final = 0.5
BUILDING_SEARCH_M: Final = 15.0
GROUND_RING_M: Final = (2.0, 15.0)
EDGE_CELLS: Final = 2  # a footprint this close to the box's edge (1 m) is cut by it
PEAK_PERCENTILE: Final = 99.0
EAVE_PERCENTILE: Final = 5.0
# Douglas-Peucker tolerance for the roof outline, in ground metres: one cell's diagonal (0.71 m).
# EVAL_REPORT 104.2 (evals/lidar_outline_tolerance.py) measured 0, 0.25, 0.5, 0.71 and 1 m on
# rasterized buildings of known shape: up to 0.25 m every stair step of a turned wall stays a
# corner (30 to 110 corners on a rectangle); 0.5 m still leaves 6 to 8 corners and up to 3.3 %
# more area than the cells; 0.71 m gives a turned rectangle its 4 corners at 10 to 45 degrees
# and an L or a T its own (7 for the L at 30 degrees), within 1 % of the cells' area except the
# rectangle at 45 degrees (3.3 % under the cells, 1.6 % under the true area); 1 m takes 2 % off
# the turned L. A jog of 1 m or less is smoothed away from 0.5 m up (Douglas-Peucker measures it
# from the line across it, half its depth).
OUTLINE_TOLERANCE_M: Final = CELL_M * math.sqrt(2)
# How the roof outline is drawn: the traced cells (EVAL_REPORT 104.2), or the alpha shape of
# the roof's points at ALPHA_SPACINGS mean point spacings (EVAL_REPORT 128.3 and 129.2: on 33
# houses with a county's roof outlines, overlap 0.769 against the cells' 0.745 as placed and
# 0.853 against 0.805 with the datum difference; area error 9 % against 21 %), or the fitted
# outline (EVAL_REPORT 139: squared lines along the cells' boundary, each on the outermost roof
# points beside it; :func:`fitted_ring`), or the squared outline (EVAL_REPORT 172: the
# building's rectangles on cells laid along its own direction, each edge on the roof's edge;
# :func:`squared_ring`).
OutlineMethod = Literal["grid", "alpha", "fitted", "squared"]
ALPHA_SPACINGS: Final = 1.5
NO_SHIFT: Final = (0.0, 0.0)
CREDIT: Final = "U.S. Geological Survey, 3D Elevation Program (3DEP) lidar"
TERMS_URL: Final = (
    "https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits"
)
_YEAR = re.compile(r"(?<=_)(\d{4})(?=_|$)")

_index_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _name_year(name: str) -> int | None:
    years = [int(y) for y in _YEAR.findall(name) if 1990 <= int(y) <= 2100]
    return max(years) if years else None


def project_year(name: str) -> int | None:
    return _name_year(name)


# The work units published since 2021 end in a letter and two digits (``AL_SWCentral_1_B22``,
# ``CA_SolanoCounty_1_A23``) and carry no four-digit year.
_SUFFIX_YEAR = re.compile(r"_[A-Z](\d{2})$")


def survey_year(name: str) -> int | None:
    """:func:`project_year`, and for a name with no four-digit year that ends in a letter and
    two digits, 2000 plus the digits (``GEO_LIDAR_SUFFIX_YEAR``, EVAL_REPORT 134.2)."""
    year = _name_year(name)
    if year is not None:
        return year
    found = _SUFFIX_YEAR.search(name)
    return None if found is None else 2000 + int(found.group(1))


def rank_projects(
    features: Sequence[dict[str, Any]], lon: float, lat: float, *, suffix_year: bool = False
) -> list[dict[str, Any]]:
    """Every project whose outline holds the point, newest first by the year in its name. A
    name without a year (``MN_FullState``, ``..._B22``) ranks after every dated one, since its
    age is unknown; ties go to the project with more points. ``suffix_year`` dates the names
    that end in a letter and two digits (:func:`survey_year`), so they rank by it."""
    covering = [
        f
        for f in features
        if isinstance(f.get("geometry"), dict) and point_in_geojson(lon, lat, f["geometry"])
    ]
    year_of = survey_year if suffix_year else project_year
    return sorted(
        covering,
        key=lambda f: (
            year_of(str(f.get("properties", {}).get("name", ""))) or 0,
            int(f.get("properties", {}).get("count") or 0),
        ),
        reverse=True,
    )


def choose_project(
    features: Sequence[dict[str, Any]], lon: float, lat: float
) -> dict[str, Any] | None:
    """The first of :func:`rank_projects`, or ``None`` when no outline holds the point."""
    ranked = rank_projects(features, lon, lat)
    return ranked[0] if ranked else None


async def load_index(client: PoliteClient, *, now: float | None = None) -> list[dict[str, Any]]:
    clock = time.monotonic() if now is None else now
    cached = _index_cache.get(INDEX_URL)
    if cached is not None and clock - cached[0] < INDEX_TTL:
        return cached[1]
    fetched = await client.get(INDEX_URL)
    data = await asyncio.to_thread(fetched.json)
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise SourceError(
            E.GEO_LIDAR_UNREADABLE, "the project index has no features", url=INDEX_URL
        )
    _index_cache[INDEX_URL] = (clock, features)
    return features


@dataclass(frozen=True, slots=True)
class Node:
    key: str  # "D-X-Y-Z"
    count: int
    bounds: tuple[float, float, float, float, float, float]


def node_bounds(
    root: Sequence[float], depth: int, x: int, y: int, z: int
) -> tuple[float, float, float, float, float, float]:
    xmin, ymin, zmin, xmax, ymax, zmax = root
    n = 2**depth
    sx, sy, sz = (xmax - xmin) / n, (ymax - ymin) / n, (zmax - zmin) / n
    return (
        xmin + x * sx,
        ymin + y * sy,
        zmin + z * sz,
        xmin + (x + 1) * sx,
        ymin + (y + 1) * sy,
        zmin + (z + 1) * sz,
    )


def _meets(b: Sequence[float], box: Sequence[float]) -> bool:
    return b[0] <= box[2] and b[3] >= box[0] and b[1] <= box[3] and b[4] >= box[1]


async def nodes_over(
    client: PoliteClient, base: str, root: Sequence[float], box: Sequence[float], *, limit: int
) -> list[Node]:
    """Every node with points whose box meets ``box`` (Mercator xmin, ymin, xmax, ymax),
    walking only the hierarchy files under such nodes."""
    found: list[Node] = []
    pending = ["0-0-0-0"]
    while pending:
        start = pending.pop()
        document = (await client.get(f"{base}/ept-hierarchy/{start}.json")).json()
        if not isinstance(document, dict):
            raise SourceError(E.GEO_LIDAR_UNREADABLE, "a hierarchy file is not an object")
        frontier = [start]
        while frontier:
            key = frontier.pop()
            count = document.get(key)
            if count is None:
                continue
            d, x, y, z = (int(v) for v in key.split("-"))
            bounds = node_bounds(root, d, x, y, z)
            if not _meets(bounds, box):
                continue
            if count == -1 and key != start:
                pending.append(key)
                continue
            if count > 0:
                found.append(Node(key, int(count), bounds))
                if len(found) > limit:
                    raise SourceError(
                        E.GEO_LIDAR_UNREADABLE, f"more than {limit} lidar tiles over the lot"
                    )
            for dx in (0, 1):
                for dy in (0, 1):
                    for dz in (0, 1):
                        frontier.append(f"{d + 1}-{2 * x + dx}-{2 * y + dy}-{2 * z + dz}")
    return found


@dataclass(frozen=True, slots=True)
class Points:
    x: NDArray[np.float64]
    y: NDArray[np.float64]
    z: NDArray[np.float64]
    cls: NDArray[np.int64]
    #: Each point's GPS time as the tile carries it (EVAL_REPORT 178); None where a tile has
    #: none. Read only to date the survey: nothing is measured from it.
    t: NDArray[np.float64] | None = None

    @staticmethod
    def concat(parts: Sequence[Points]) -> Points:
        if not parts:
            empty = np.zeros(0)
            return Points(empty, empty, empty, np.zeros(0, dtype=np.int64))
        times = [p.t for p in parts]
        return Points(
            np.concatenate([p.x for p in parts]),
            np.concatenate([p.y for p in parts]),
            np.concatenate([p.z for p in parts]),
            np.concatenate([p.cls for p in parts]),
            None
            if any(t is None for t in times)
            else np.concatenate([t for t in times if t is not None]),
        )


def decode_laz(data: bytes) -> Points:
    """One LAZ tile's coordinates and classes (CPU: call through ``asyncio.to_thread``)."""
    import laspy

    try:
        las = laspy.read(io.BytesIO(data))
    except Exception as exc:  # laspy raises several types for a bad file
        raise SourceError(E.GEO_LIDAR_UNREADABLE, f"a tile is not readable LAZ: {exc}") from exc
    return Points(
        np.asarray(las.x, dtype=np.float64),
        np.asarray(las.y, dtype=np.float64),
        np.asarray(las.z, dtype=np.float64),
        np.asarray(las.classification, dtype=np.int64),
        gps_time(las),
    )


def gps_time(las: Any) -> NDArray[np.float64] | None:
    """A decoded tile's GPS times (``laspy``), or None for a point format without them."""
    if "gps_time" not in las.point_format.dimension_names:
        return None
    return np.asarray(las.gps_time, dtype=np.float64)


def flown_of(
    x: NDArray[np.float64],
    y: NDArray[np.float64],
    t: NDArray[np.float64] | None,
    box: Sequence[float],
    building: Building | None,
    lon: float,
) -> source_dates.Flown:
    """The days the points over the building (else over the area read) were flown, from
    their GPS time (:func:`basis.geo.source_dates.flown_days`, EVAL_REPORT 178)."""
    outline = [to_mercator(a, b) for a, b in building.outline] if building is not None else None
    today = datetime.now(UTC).date()
    if t is None:
        return source_dates.flown_days(None, lon=lon, today=today)
    mask, over = source_dates.points_over(x, y, box, outline)
    return source_dates.flown_days(t[mask], lon=lon, today=today, over=over)


@dataclass(frozen=True, slots=True)
class Building:
    footprint_m2: float
    peak_m: float
    max_m: float
    eave_m: float
    ground_elevation_m: float
    points: int
    distance_m: float  # 0 when the pin is on it
    outline_cells: int
    # The footprint comes within 1 m of the edge of the area read: it may be cut there, or be a
    # block of attached roofs that runs to it (EVAL_REPORT 101.5). Cautious: a building that
    # just fits is flagged too, and attached roofs merged well inside the area are not.
    reaches_box_edge: bool = False
    # The roof outline, (lon, lat) corners counter-clockwise, the first not repeated at the end
    # (EVAL_REPORT 104.2). Empty for a summary stored before it existed.
    outline: tuple[tuple[float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class LidarSummary:
    project: str
    year: int | None
    ept_url: str
    points: int
    box_area_m2: float
    density_per_m2: float
    building_points: int
    ground_points: int
    building: Building | None
    nodes: int
    bytes: int
    # Newer projects over the point that had no point in the box, passed over (EVAL_REPORT
    # 101.5: an index outline can be coarser than the project's data).
    skipped: tuple[str, ...] = ()
    # How the building's outline was drawn (EVAL_REPORT 129.2): "grid" also where the alpha
    # shape was asked for and could not be drawn.
    outline_method: str = "grid"
    # The days the points over the building were flown, read from their GPS time
    # (EVAL_REPORT 178); None for a summary made before it was read. The gather stores it
    # as the record's dates (GEO_SOURCE_DATES), never as itself.
    flown: source_dates.Flown | None = None


Vertex = tuple[int, int]


def trace_outline(mask: NDArray[np.bool_]) -> list[Vertex]:
    """The outer boundary of a hole-free, 4-connected mask (``mask[i, j]``: ``i`` east, ``j``
    north) along its cell edges: the corners ``(i, j)`` (cell-edge coordinates) of one closed
    ring, counter-clockwise, starting at the lowest then leftmost corner, the first not repeated.
    Each cell side that borders an empty cell is a directed edge with the cell on its left; the
    edges are walked from vertex to vertex and the straight runs merged to their ends. A vertex
    with two ways on (two cells meeting only at a corner) takes the left turn."""
    m = np.pad(np.asarray(mask, dtype=bool), 1)
    inner = m[1:-1, 1:-1]
    if not inner.any():
        return []
    sides = (
        (inner & ~m[1:-1, :-2], (0, 0), (1, 0)),  # south side, walked east
        (inner & ~m[2:, 1:-1], (1, 0), (1, 1)),  # east side, walked north
        (inner & ~m[1:-1, 2:], (1, 1), (0, 1)),  # north side, walked west
        (inner & ~m[:-2, 1:-1], (0, 1), (0, 0)),  # west side, walked south
    )
    out_edges: dict[Vertex, list[Vertex]] = {}
    for found, a, b in sides:
        for i, j in zip(*np.nonzero(found), strict=True):
            start = (int(i) + a[0], int(j) + a[1])
            out_edges.setdefault(start, []).append((int(i) + b[0], int(j) + b[1]))
    start = min(out_edges, key=lambda v: (v[1], v[0]))
    ring = [start]
    here, heading = start, (1, 0)
    for _ in range(sum(len(v) for v in out_edges.values()) + 1):
        ways = out_edges[here]
        nxt = ways[0] if len(ways) == 1 else _left_turn(here, heading, ways)
        ways.remove(nxt)
        heading = (nxt[0] - here[0], nxt[1] - here[1])
        if nxt == start:
            break
        ring.append(nxt)
        here = nxt
    # Only the corners: a vertex whose way in and way out are the same direction is dropped.
    n = len(ring)
    step = [
        (ring[(k + 1) % n][0] - ring[k][0], ring[(k + 1) % n][1] - ring[k][1]) for k in range(n)
    ]
    return [v for k, v in enumerate(ring) if step[k - 1] != step[k]]


def _left_turn(here: Vertex, heading: Vertex, ways: list[Vertex]) -> Vertex:
    """Of two ways on from a corner two cells share, the one turning most counter-clockwise."""

    def turn(v: Vertex) -> float:
        d = (v[0] - here[0], v[1] - here[1])
        return math.atan2(
            heading[0] * d[1] - heading[1] * d[0], heading[0] * d[0] + heading[1] * d[1]
        )

    return max(ways, key=turn)


def simplify_ring(
    points: Sequence[tuple[float, float]], tolerance: float
) -> list[tuple[float, float]]:
    """Douglas-Peucker on a closed ring (D. H. Douglas and T. K. Peucker, 1973): split at the
    first corner and the corner farthest from it, simplify each half, keep the order. A ring of
    four or fewer corners, or a tolerance of 0, comes back as it is."""
    pts = [(float(x), float(y)) for x, y in points]
    if tolerance <= 0 or len(pts) <= 4:
        return pts
    far = max(range(len(pts)), key=lambda k: math.dist(pts[0], pts[k]))
    first = _douglas_peucker(pts[: far + 1], tolerance)
    second = _douglas_peucker([*pts[far:], pts[0]], tolerance)
    return first[:-1] + second[:-1]


def _douglas_peucker(
    path: list[tuple[float, float]], tolerance: float
) -> list[tuple[float, float]]:
    keep = [False] * len(path)
    keep[0] = keep[-1] = True
    stack = [(0, len(path) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo < 2:
            continue
        (ax, ay), (bx, by) = path[lo], path[hi]
        length = math.hypot(bx - ax, by - ay)
        best, at = -1.0, -1
        for k in range(lo + 1, hi):
            px, py = path[k]
            d = (
                abs((bx - ax) * (ay - py) - (ax - px) * (by - ay)) / length
                if length > 0
                else math.hypot(px - ax, py - ay)
            )
            if d > best:
                best, at = d, k
        if best > tolerance:
            keep[at] = True
            stack += [(lo, at), (at, hi)]
    return [p for p, k in zip(path, keep, strict=True) if k]


def outline_of(
    mask: NDArray[np.bool_],
    *,
    west_m: float,
    south_m: float,
    cx: float,
    cy: float,
    k: float,
    tolerance: float = OUTLINE_TOLERANCE_M,
) -> tuple[tuple[float, float], ...]:
    """The roof outline in (lon, lat): the traced corners in ground metres east and north of
    the pin, simplified, then through the exact inverse of :func:`measure`'s cell mapping."""
    from basis.domain.traced import ring_problem

    corners = trace_outline(mask)
    if len(corners) < 3:
        return ()
    metres = [(west_m + i * CELL_M, south_m + j * CELL_M) for i, j in corners]
    simple = simplify_ring(metres, tolerance)
    if len(simple) < 3 or ring_problem(simple) is not None:
        simple = metres
    return tuple(from_mercator(cx + e / k, cy + n / k) for e, n in simple)


def alpha_ring(
    east: NDArray[np.float64], north: NDArray[np.float64], plan_m2: float
) -> list[tuple[float, float]]:
    """The roof outline as the alpha shape of the roof's points (ground metres east and
    north), at :data:`ALPHA_SPACINGS` times their mean spacing over ``plan_m2`` (the area of
    the building's cells), simplified at :data:`OUTLINE_TOLERANCE_M`; the unsimplified alpha
    shape where the simplification is not a simple ring. Empty where no alpha shape can be
    drawn (fewer than three points, points on one line): the caller keeps the cells' outline.
    Exactly the candidate EVAL_REPORT 128.3 scored (``evals.outline_eval``'s alpha-1.5L)."""
    from basis.geo import outline as shapes

    if east.size < 3 or plan_m2 <= 0:
        return []
    radius = ALPHA_SPACINGS * shapes.mean_spacing(int(east.size), plan_m2)
    ring = shapes.alpha_shape(np.column_stack([east, north]), radius)
    if len(ring) < 3:
        return []
    simple = simplify_ring(ring, OUTLINE_TOLERANCE_M)
    usable = len(simple) >= 3 and shapes.is_simple_ccw(simple)
    return simple if usable else ring if shapes.is_simple_ccw(ring) else []


def fitted_ring(
    mask: NDArray[np.bool_],
    east: NDArray[np.float64],
    north: NDArray[np.float64],
    *,
    west_m: float,
    south_m: float,
) -> list[tuple[float, float]]:
    """The roof outline as squared lines fitted to the building's cells and roof points
    (ground metres east and north; :func:`basis.geo.outline.fitted_outline`, EVAL_REPORT 139):
    the cells' boundary says which edges the roof has, and each edge sits on the outermost
    roof points beside it. Empty where no such ring can be drawn (fewer than three roof
    points, lines that do not close into a simple ring): the caller keeps the cells' outline."""
    from basis.geo import outline as shapes

    if east.size < 3:
        return []
    ring = shapes.fitted_outline(
        mask, np.column_stack([east, north]), west=west_m, south=south_m, cell=CELL_M
    )
    return ring if len(ring) >= 3 and shapes.is_simple_ccw(ring) else []


def squared_ring(
    mask: NDArray[np.bool_],
    east: NDArray[np.float64],
    north: NDArray[np.float64],
    *,
    west_m: float,
    south_m: float,
) -> list[tuple[float, float]]:
    """The roof outline squared to the building's two directions, each edge on the roof's
    edge (ground metres east and north; :func:`basis.geo.outline.squared_outline`, EVAL_REPORT
    172). Empty where no such ring is drawn (too few roof points, a shape two directions do
    not draw): the caller keeps the cells' outline."""
    from basis.geo import outline as shapes

    if east.size < 3:
        return []
    ring = shapes.squared_outline(
        mask, np.column_stack([east, north]), west=west_m, south=south_m, cell=CELL_M
    )
    return ring if len(ring) >= 3 and shapes.is_simple_ccw(ring) else []


def measure(
    points: Points,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    shift_m: tuple[float, float] = NO_SHIFT,
    outline: OutlineMethod = "grid",
) -> tuple[int, float, Building | None]:
    """``(points in box, box ground area, the building)`` (pure; see the module docstring).

    ``shift_m``: the metres east and north that put the tiles' points on the pin's datum
    (:func:`basis.geo.datum.lidar_shift_m`; ``(0, 0)``: none). ``outline``: how the ring is
    drawn. The defaults are the summary as it was before EVAL_REPORT 129."""
    in_box, area, building, _ = measure_drawn(
        points, lon, lat, box, shift_m=shift_m, outline=outline
    )
    return in_box, area, building


def measure_drawn(
    points: Points,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    shift_m: tuple[float, float] = NO_SHIFT,
    outline: OutlineMethod = "grid",
) -> tuple[int, float, Building | None, str]:
    """:func:`measure`, and how the outline was drawn: ``outline``, or "grid" where the alpha
    shape was asked for and could not be drawn (and where there is no building)."""
    from scipy import ndimage

    k = math.cos(math.radians(lat))
    xmin, ymin, xmax, ymax = box
    inside = (points.x >= xmin) & (points.x <= xmax) & (points.y >= ymin) & (points.y <= ymax)
    x, y, z, cls = points.x[inside], points.y[inside], points.z[inside], points.cls[inside]
    area = (xmax - xmin) * k * (ymax - ymin) * k
    # (cx, cy) is the pin on WGS 84: where the outline is placed. (px, py) is the same spot in
    # the points' frame: everything is measured east and north of it. With no shift they are
    # one point.
    cx, cy = to_mercator(lon, lat)
    px, py = cx - shift_m[0] / k, cy - shift_m[1] / k
    east, north = (x - px) * k, (y - py) * k
    west_m, south_m = (xmin - px) * k, (ymin - py) * k
    nx = max(1, math.ceil((xmax - xmin) * k / CELL_M))
    ny = max(1, math.ceil((ymax - ymin) * k / CELL_M))

    def cell(
        e: NDArray[np.float64], n: NDArray[np.float64]
    ) -> tuple[NDArray[np.int64], NDArray[np.int64]]:
        i = np.clip(((e - west_m) / CELL_M).astype(np.int64), 0, nx - 1)
        j = np.clip(((n - south_m) / CELL_M).astype(np.int64), 0, ny - 1)
        return i, j

    is_b = cls == BUILDING
    if not is_b.any():
        return int(inside.sum()), area, None, "grid"
    bi, bj = cell(east[is_b], north[is_b])
    grid = np.zeros((nx, ny), dtype=bool)
    grid[bi, bj] = True
    grid = ndimage.binary_closing(grid, structure=np.ones((3, 3)), border_value=0)
    grid = ndimage.binary_fill_holes(grid)
    labels, count = ndimage.label(grid)
    if count == 0:
        return int(inside.sum()), area, None, "grid"
    pi, pj = cell(np.array([0.0]), np.array([0.0]))
    label = int(labels[pi[0], pj[0]])
    distance = 0.0
    if label == 0:
        ii, jj = np.nonzero(labels)
        d = np.hypot((ii + 0.5) * CELL_M + west_m, (jj + 0.5) * CELL_M + south_m)
        nearest = int(np.argmin(d))
        distance = float(d[nearest])
        if distance > BUILDING_SEARCH_M:
            return int(inside.sum()), area, None, "grid"
        label = int(labels[ii[nearest], jj[nearest]])
    mask = labels == label
    footprint = float(mask.sum()) * CELL_M * CELL_M
    # Within EDGE_CELLS of the box: the closing above treats outside the box as empty, so it
    # trims the outermost cell of a building that runs past it.
    m = EDGE_CELLS
    reaches_edge = bool(
        mask[:m, :].any() or mask[-m:, :].any() or mask[:, :m].any() or mask[:, -m:].any()
    )
    edge = mask & ~ndimage.binary_erosion(mask, structure=np.ones((3, 3)), border_value=0)
    on = mask[bi, bj]
    bz = z[is_b][on]
    near = ndimage.binary_dilation(mask, iterations=int(GROUND_RING_M[1] / CELL_M))
    close = ndimage.binary_dilation(mask, iterations=int(GROUND_RING_M[0] / CELL_M))
    ring = near & ~close
    is_g = cls == GROUND
    gi, gj = cell(east[is_g], north[is_g])
    gz = z[is_g][ring[gi, gj]]
    if gz.size == 0 or bz.size == 0:
        return int(inside.sum()), area, None, "grid"
    ground = float(np.median(gz))
    peak = float(np.percentile(bz, PEAK_PERCENTILE)) - ground
    eave = float(np.percentile(bz, EAVE_PERCENTILE)) - ground
    ring = outline_of(mask, west_m=west_m, south_m=south_m, cx=cx, cy=cy, k=k)
    drawn_as = "grid"
    if outline == "alpha":
        drawn = alpha_ring(east[is_b][on], north[is_b][on], footprint)
    elif outline == "fitted":
        drawn = fitted_ring(mask, east[is_b][on], north[is_b][on], west_m=west_m, south_m=south_m)
    elif outline == "squared":
        drawn = squared_ring(mask, east[is_b][on], north[is_b][on], west_m=west_m, south_m=south_m)
    else:
        drawn = []
    if drawn:
        ring = tuple(from_mercator(cx + e / k, cy + n / k) for e, n in drawn)
        drawn_as = outline
    return (
        int(inside.sum()),
        area,
        Building(
            footprint_m2=footprint,
            peak_m=peak,
            max_m=float(bz.max()) - ground,
            eave_m=eave,
            ground_elevation_m=ground,
            points=int(bz.size),
            distance_m=distance,
            outline_cells=int(edge.sum()),
            reaches_box_edge=reaches_edge,
            outline=ring,
        ),
        drawn_as,
    )


MAX_PROJECTS: Final = 3


async def summarize(
    client: PoliteClient,
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    *,
    max_nodes: int,
    shift_m: tuple[float, float] = NO_SHIFT,
    outline: OutlineMethod = "grid",
    suffix_year: bool = False,
) -> LidarSummary | None:
    """The lidar summary for the point, from the newest project with points in the box.

    ``None`` when no project covers the point, or when none of the first ``MAX_PROJECTS`` that
    do has a point in the box (an index outline can be coarser than the data: EVAL_REPORT
    101.5, the Lincoln Memorial). The projects passed over are listed in ``skipped``.
    ``shift_m`` and ``outline`` are :func:`measure`'s; ``suffix_year`` is
    :func:`rank_projects`'s, and the summary's year is then :func:`survey_year`'s."""
    features = await load_index(client)
    skipped: list[str] = []
    for project in rank_projects(features, lon, lat, suffix_year=suffix_year)[:MAX_PROJECTS]:
        summary = await _read_project(
            client, project, lon, lat, box_lonlat, max_nodes, shift_m, outline
        )
        if suffix_year:
            summary = replace(summary, year=survey_year(summary.project))
        if summary.points > 0:
            return replace(summary, skipped=tuple(skipped))
        skipped.append(summary.project)
    return None


async def _read_project(
    client: PoliteClient,
    project: dict[str, Any],
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    max_nodes: int,
    shift_m: tuple[float, float] = NO_SHIFT,
    outline: OutlineMethod = "grid",
) -> LidarSummary:
    props = project.get("properties", {})
    name = str(props.get("name", ""))
    ept_url = str(props.get("url", ""))
    if not ept_url.endswith("/ept.json"):
        raise SourceError(E.GEO_LIDAR_UNREADABLE, f"project {name} has no ept.json url")
    base = ept_url[: -len("/ept.json")]
    meta = (await client.get(ept_url)).json()
    srs = (meta.get("srs") or {}) if isinstance(meta, dict) else {}
    if str(srs.get("horizontal")) != "3857" or meta.get("dataType") != "laszip":
        raise SourceError(
            E.GEO_LIDAR_UNREADABLE,
            f"project {name}: srs {srs.get('horizontal')!r}, data {meta.get('dataType')!r}",
            url=ept_url,
        )
    root = meta["bounds"]
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    box = (x0, y0, x1, y1)
    nodes = await nodes_over(client, base, root, box, limit=max_nodes)
    parts: list[Points] = []
    size = 0
    for node in nodes:
        fetched = await client.get(f"{base}/ept-data/{node.key}.laz")
        size += len(fetched.content)
        parts.append(await asyncio.to_thread(decode_laz, fetched.content))
    points = Points.concat(parts)
    in_box, area, building, drawn_as = await asyncio.to_thread(
        measure_drawn, points, lon, lat, box, shift_m=shift_m, outline=outline
    )
    inside = (points.x >= x0) & (points.x <= x1) & (points.y >= y0) & (points.y <= y1)
    return LidarSummary(
        project=name,
        year=project_year(name),
        ept_url=ept_url,
        points=in_box,
        box_area_m2=area,
        density_per_m2=in_box / area if area > 0 else 0.0,
        building_points=int((points.cls[inside] == BUILDING).sum()),
        ground_points=int((points.cls[inside] == GROUND).sum()),
        building=building,
        nodes=len(nodes),
        bytes=size,
        outline_method=drawn_as,
        flown=await asyncio.to_thread(flown_of, points.x, points.y, points.t, box, building, lon),
    )


def box_around(lon: float, lat: float, half_m: float) -> tuple[float, float, float, float]:
    """A lon/lat box ``half_m`` ground metres each way from the point."""
    cx, cy = to_mercator(lon, lat)
    h = half_m / math.cos(math.radians(lat))
    west, south = from_mercator(cx - h, cy - h)
    east, north = from_mercator(cx + h, cy + h)
    return (west, south, east, north)
