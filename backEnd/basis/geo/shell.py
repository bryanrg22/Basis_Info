"""The building shell from 3DEP lidar, with no model call (EVAL_REPORT 105, method M1 of
``docs/review_2026-10-15/AI_MEASUREMENT_PLAN.md``).

:func:`derive` takes the points over the lot (:class:`ShellPoints`, read by
:func:`read_points` exactly as :mod:`basis.geo.lidar` reads them, with the return numbers kept)
and drafts the shell quantities a takeoff needs: the wall footprint and perimeter, the eave and
ridge heights, the roof's planes, pitch and surface, the eave (gutter) length and the gross
wall face. It is pure (no I/O) and deterministic (the plane search uses a fixed seed). Nothing
in the priced path calls it yet: the wiring into the takeoff is a later step, behind
``GEO_SHELL``.

**The steps, and the standard each follows.**

1. *The building's points.* Where the project classified buildings (ASPRS class 6), those
   points, gridded, closed and hole-filled exactly as :func:`basis.geo.lidar.measure` grids
   them (so with no neck the roof's cells, eave and peak are the summary's). Where it did not
   (EVAL_REPORT 103: 6 of 8 houses' projects never classified buildings), the points are
   classified here the way LAStools' ``lasclassify`` does (its README: points at least
   ``-ground_offset 2`` m above the ground that form planar regions, ``-planar 0.1`` m, are
   roofs): the height above a ground surface made from the project's own ground class (1 m
   cells, the empty ones filled from the nearest); a pulse that came back once (``RETURNS``:
   77 to 88 % of class-6 points, 1 to 2 % of vegetation, EVAL_REPORT 105.2); then a plane
   fitted to each point's ``PLANAR_K`` nearest neighbours, and a point is roof when they sit
   within ``PLANAR_STD_M`` of it, reach no farther than ``PLANAR_REACH_M`` and the plane is not
   steeper than ``MAX_ROOF_SLOPE_DEG``. Classes the project marked as something else (ground,
   vegetation, noise, water, bridge) are never roof. The roof's edge, where a pulse hits the
   eave and the ground and so comes back twice, is grown back ``GROW_M`` on the roof's own
   planes. The part under the pin is cut from parts joined to it only by a neck narrower than
   about ``2 * NECK_M`` (:func:`split_necks`: a neighbour the closing bridged). With
   ``GEO_SHELL_PIECES=one`` the part is kept to one connected piece (EVAL_REPORT 131.1).
2. *The roof outline* (as flown, eaves included): the building's cells traced and simplified
   by :func:`basis.geo.lidar.trace_outline` and :func:`basis.geo.lidar.simplify_ring`
   (EVAL_REPORT 104.2); with ``outline="alpha"`` (``GEO_LIDAR_OUTLINE``, EVAL_REPORT 129.2)
   the alpha shape of the roof's points (:func:`basis.geo.lidar.alpha_ring`), and with
   ``outline="fitted"`` (EVAL_REPORT 139) squared lines along the cells' boundary, each on the
   outermost roof points beside it (:func:`basis.geo.lidar.fitted_ring`), and with
   ``outline="squared"`` (EVAL_REPORT 172) rectangles along the building's direction, each
   edge on the roof's edge (:func:`basis.geo.lidar.squared_ring`); the cells' outline where
   the one asked for cannot be drawn. The walls, the eaves and rakes and the gutter follow the
   outline drawn; the roof's plan area and its planes stay the cells'. ``shift_m``
   (``GEO_LIDAR_DATUM``, EVAL_REPORT 129.1) places the shell on the pin's datum: the pin is
   looked up where it is among the tiles' points and every lon/lat is on WGS 84; no length,
   area or height changes.
3. *The walls*: the roof outline moved inward by the eave overhang (a mitred offset of every
   edge; a ring the offset would fold is offset on a 5 cm raster instead). The overhang is not
   visible to this lidar (EVAL_REPORT 105.2 found 3 to 29 returns under the eaves of a house),
   so it is a prior: ``overhang_m`` (default ``OVERHANG_PRIOR_M``, 18 in, the middle of the 12
   to 24 in trade guides give for houses and the most the IRC allows unsupported). No walls
   are drafted for a building that reaches the edge of the area read.
4. *Heights* above the ground ring (the ground class's median 2 to 15 m outside the outline,
   as :mod:`basis.geo.lidar`): ``eave_m`` the 5th percentile of the roof's points and the ridge
   the 99th, the summary's own reading; ``eave_main_m`` the eave edges' heights (step 6)
   grouped into levels, the highest level holding at least ``MAIN_LEVEL_SHARE`` of the eave
   length (:func:`main_eave`): a porch roof or a one-storey wing is not the wall height of a
   two-storey house, and the 5th percentile reads them. The wall height is the main eave.
5. *Roof planes* by RANSAC (M. A. Fischler and R. C. Bolles, 1981) with the normal check of
   R. Schnabel, R. Wahl and R. Klein, "Efficient RANSAC for point-cloud shape detection" (2007):
   a plane through three points is scored by the points within ``PLANE_DISTANCE_M`` of it
   whose own normal is within ``PLANE_NORMAL_DEG`` of its normal; the best is refitted to its
   points by least squares and removed, until no plane has ``MIN_PLANE_POINTS``. Each roof
   cell takes the plane most of its points belong to (the nearest planed cell where it has
   none); the roof surface is the sum of the cells' plan area over the cosine of their plane's
   slope, the standard plan area x sqrt(1 + (rise/run)^2). Points along a ridge, whose
   neighbours straddle it, can form a thin flat strip (a few % of the roof's plan).
6. *Eaves and rakes*: an outline edge is an eave where the roof inside it slopes down toward it
   (the planes of the points within ``EDGE_BAND_M`` inside the edge, one vote a point: the
   descent direction within 45 degrees of the edge's outward normal), a rake where it runs
   along the slope; on a flat plane (under ``FLAT_DEG``) every edge counts as an eave. An
   eave's height is where its planes meet the edge. The gutter is the eaves' length on the
   roof outline (the gutter hangs at the roof's edge).
7. *The wall face* (siding before openings): the wall perimeter times the wall height.

A quantity that cannot be read is not guessed: :class:`Shell` carries a ``code`` for each part
it refuses (no building under the pin, no ground class, trees over more than
``MAX_CANOPY_SHARE`` of the roof, the building at the edge of the area read, walls that do not
survive the offset, no roof plane found), and the numbers it could read. The footprint is
drafted but reads high wherever a porch sits under the roof (EVAL_REPORT 105.1): the takeoff
should keep the appraisal's GLA for it.
"""

from __future__ import annotations

import asyncio
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

from basis.errors.codes import E
from basis.geo import lidar
from basis.geo.geometry import from_mercator, to_mercator
from basis.geo.http import PoliteClient, SourceError

MAX_PROJECTS: Final = lidar.MAX_PROJECTS
CELL_M: Final = lidar.CELL_M
# Classes that are never roof: ground, the three vegetation classes, low and high noise,
# water, bridge deck (ASPRS LAS 1.4 R15 table 17).
NOT_ROOF: Final = frozenset({2, 3, 4, 5, 7, 9, 17, 18})
# Old projects use three of those classes differently (EVAL_REPORT 134). Before the LAS 1.4
# overlap flag (USGS Lidar Base Specification 1.0, 2012: "Overlap points are classified using
# the Standard Class values + 16"), 17 and 18 are the overlap copies of classes 1 and 2: real
# returns, and in a swath's overlap most of the roof. A group of 2007 Florida projects keeps
# its off-nadir returns in class 7. A project is read as old from the points themselves, since
# the tiles carry no usable format field: class 17 at this share of the area's points (171 of
# 172 old projects that use the classes, 0 of 71 modern ones: a bridge deck or noise is never
# this much), and class 7 at its own share with next to none of it below the ground (noise is).
OLD_CLASSES: Final = frozenset({17, 18})
OLD_OVERLAP_SHARE: Final = 0.01
OLD_NOISE_CLASS: Final = 7
OLD_NOISE_SHARE: Final = 0.10
OLD_NOISE_BELOW_M: Final = -1.0
OLD_NOISE_BELOW_SHARE: Final = 0.02
GROUND_CELL_M: Final = 1.0
MIN_HEIGHT_M: Final = 2.0  # lasclassify -ground_offset 2
PLANAR_K: Final = 10
PLANAR_STD_M: Final = 0.10  # lasclassify -planar 0.1
PLANAR_REACH_M: Final = 2.0
MAX_ROOF_SLOPE_DEG: Final = 65.0
MIN_FOOTPRINT_M2: Final = 20.0
# 18 in: the middle of the 12 to 24 in trade guides give for a house's eaves (EVAL_REPORT 105).
OVERHANG_PRIOR_M: Final = 0.4572
FINE_CELL_M: Final = 0.05
PLANE_DISTANCE_M: Final = 0.15
PLANE_NORMAL_DEG: Final = 20.0
MIN_PLANE_POINTS: Final = 12
MAX_PLANES: Final = 24
RANSAC_ITERATIONS: Final = 300
RANSAC_SEED: Final = 105
EDGE_BAND_M: Final = 1.5
NECK_M: Final = 1.0  # parts joined by a neck under about 2 m wide are told apart
GROW_M: Final = 1.0  # the own classification's roof edge is grown back this far
LEVEL_GAP_M: Final = 1.5  # eave heights this far apart are different levels
MAIN_LEVEL_SHARE: Final = 0.25  # the main eave's level holds at least this share
# The roof that starts a level above the main eave (GEO_SHELL_UPPER_ROOF, EVAL_REPORT 206).
UPPER_ROOF_SLOPE_DEG: Final = 10.0  # a flatter plane is a ridge strip or a hip's flat top
UPPER_ROOF_FOOT_PCT: Final = 5.0  # where a plane starts: this percentile of its returns' heights
UPPER_ROOF_SHARE: Final = 0.20  # marked from this share of the roof's planed returns
# Trees over the roof: refuse when this share of the roof's cells has a first-of-many
# return more than 0.5 m above the roof (EVAL_REPORT 105.2).
MAX_CANOPY_SHARE: Final = 0.25
FLAT_DEG: Final = 2.0
STOREY_EAVE_M: Final = (5.0, 8.0)  # eaves under 5 m: one storey; under 8 m: two; else three
# The wall height read again (EVAL_REPORT 135): how many re-reads, the share of the points
# each leaves out, how far from the re-reads' median one may be and still agree with it, and
# the share of the re-reads that must agree for the height to be called steady.
REREADS: Final = 9
REREAD_DROP: Final = 0.01
REREAD_SEED: Final = 2000
REREAD_AGREE: Final = 0.10
REREAD_STEADY: Final = 0.85  # of nine: eight
# One side's own ground (EVAL_REPORT 153): the ground points this far outside the roof
# outline, the fewest that make a side's ground, and how far from a side's outward normal a
# point may lie and still be that side's. The strip starts 0.5 m out (the lidar sees no ground
# under an eave) and ends 2 m out: the codes take grade within 6 ft of the walls, and on a
# slope ground farther out is farther from the wall's own. The walls measured do not choose
# between 2, 3 and 5 m (3.3, 3.3 and 3.5 %); the wider strips read the two sloped walls
# taller. When a side's ground replaces the building's is
# :data:`basis.geo.facade.SIDE_GRADE_MIN_M`.
SIDE_GRADE_STRIP_M: Final = (0.5, 2.0)
# ``GEO_SHELL_SIDE_GRADE_RULE=ramp`` (EVAL_REPORT 200): the strip a side's ground is read in
# under the ramp rule, a metre deeper, where the grid and the squared outline's readings of
# one side lie closer together.
SIDE_GRADE_RAMP_STRIP_M: Final = (0.5, 3.0)
SIDE_GRADE_MIN_POINTS: Final = 5
SIDE_GRADE_FACING_DEG: Final = 45.0

Classification = Literal["auto", "lidar", "own"]
# Which returns may be roof in the own classification: every one, single returns only, or
# single returns and the last return of a pulse that came back several times.
Returns = Literal["any", "single", "single_or_last"]
RETURNS: Final[Returns] = "single"
# What the neck split returns when the pin's part comes back in more than one piece: all of
# them, as before, or the one piece that holds the pin's eroded part (EVAL_REPORT 131.1).
Pieces = Literal["all", "one"]
OldClasses = Literal["off", "read"]
#: ``GEO_SHELL_ROUGH_ROOFS`` (EVAL_REPORT 209): what is done when the own classification finds
#: no building. ``off``: the refusal stands, as before. ``retry``: where a building footprint
#: is on record at the pin, the read is made once more with the flatness limit at
#: :data:`ROUGH_PLANAR_STD_M`, and stands only if it finds a building. With no footprint on
#: record nothing is read again: a rougher roof is harder to tell from a tree, and the draft
#: step's size check needs that footprint to weigh what was found.
RoughRoofs = Literal["off", "retry"]
#: The flatness limit of that second read: a point and its neighbours may lie this far
#: (standard deviation, metres) off their plane. ``PLANAR_STD_M`` (0.10) is ``lasclassify``'s
#: default; its documentation raises it for noisier points. The federal specification lets
#: two overlapping flight lines differ by 0.08 m (root mean square), 0.16 m at most, on top of
#: 0.06 m within one: 0.15 m is under that maximum. Whether two lines are what makes the
#: stored roofs rough is not established. EVAL_REPORT 209 has 0.12, 0.15 and 0.20 m compared.
ROUGH_PLANAR_STD_M: Final = 0.15
#: ``GEO_SHELL_WALL_PLANES`` (EVAL_REPORT 150): what becomes of a fitted plane steeper than
#: :data:`WALL_ANGLE_DEG`. ``keep``: it is a roof plane like any other, as before. ``drop``:
#: it is a wall (or a dormer's cheek, or the edge of a tree), not roof.
WallPlanes = Literal["keep", "drop"]
#: The slope from the horizontal above which a plane is a wall: 3D BAG's ``roofer``
#: (``wall_angle_threshold``, 72.542397 degrees: a normal whose vertical part is under 0.3).
#: Building codes put the line lower (an exterior wall is 60 degrees or more), and a mansard's
#: lower slope lies between the two; on the 1,016 planes of section 150's roofs 4 lie between
#: 60 and 72.5 degrees and none between 72.5 and 80.
WALL_ANGLE_DEG: Final = 72.5
#: EVAL_REPORT 154: how far outside a footprint on record a point may still be the building's
#: when the roof is kept to it (:func:`derive`'s ``keep_to``).
KEEP_MARGIN_M: Final = 2.0
#: How far a footprint on record may be moved to sit on the roof the lidar saw.
KEEP_ALIGN_M: Final = 4.0
KeepAlign = Literal["off", "edges", "overlap", "clear"]
#: ``clear`` moves a footprint only when the move covers more roof by this share of the
#: footprint's own cells: about what a 1.5 m move of a house's footprint uncovers, twice the
#: 0.7 m the layer's footprints sit from a county's outlines at the median (EVAL_REPORT 154).
KEEP_CLEAR_GAIN: Final = 0.10
#: Measured (EVAL_REPORT 154): on the county's houses no footprint is 1.5 m off and ``clear``
#: moves none; on 15 of the coverage houses it moves one, and a reader found the move right on
#: 11 and wrong on 1 (no roof under the pin; refused either way). ``edges`` and ``overlap``
#: move footprints that sit right, and leave them farther from the county's outlines.
KEEP_ALIGN: Final[KeepAlign] = "clear"
KeepWhen = Literal["off", "larger", "always"]
#: The first roof is read again, kept to the footprint, when it holds more than this many
#: times the footprint's area.
KEEP_OVER: Final = 1.5
#: ``GEO_SHELL_KEEP_BY`` (EVAL_REPORT 201): which area of the first roof that line is put to.
#: ``outline``: the outline drawn (as it was). ``grid``: the cells' own outline whichever
#: outline is drawn, the area the line was measured on (section 154 drew the grid outline);
#: the squared outline is drawn half a point spacing outward and squares the corners off, so
#: the same roof can be under the line by one and over it by the other.
KeepBy = Literal["outline", "grid"]
#: EVAL_REPORT 202: a point the kept read leaves out counts as beside the kept roof within
#: this far of one of its points (about two point spacings of a sparse scan).
LEFT_OUT_BESIDE_M: Final = 1.0
#: ``GEO_SHELL_KEEP_LEFT_OUT`` (EVAL_REPORT 202). ``off``: the kept read's note as it was.
#: ``flag``: the note also says what the kept read left out of the first roof
#: (:func:`left_out`) and whether that looks like a part of this building
#: (:func:`left_out_marked`). Neither changes the shell.
KeepLeftOut = Literal["off", "flag"]
UpperRoofMode = Literal["off", "flag"]
#: What is left out is marked as a possible part of this building when the roof cells lost
#: are at least ``min_m2``, at least ``min_on_planes`` of the points left out lay on a roof
#: plane of the first read (a tree's do not), and they are at most ``max_share`` of the first
#: roof's points (a neighbour's roof joined on is more). Measured (EVAL_REPORT 202) on the
#: kept reads with a known answer: marked 4 of the 6 that left out this building's roof and
#: 4 of the 15 that did not; a rule frozen before half the houses were read.
LEFT_OUT_PART: Final[Mapping[str, float]] = {
    "min_m2": 10.0,
    "min_on_planes": 0.8,
    "max_share": 0.35,
}


# ------------------------------------------------------------------ the points


@dataclass(frozen=True, slots=True)
class ShellPoints:
    """The points over the lot as read from the tiles: Mercator ``x``, ``y`` (EPSG:3857), ``z``
    in metres, the ASPRS class, and the pulse's return number and number of returns."""

    x: NDArray[np.float64]
    y: NDArray[np.float64]
    z: NDArray[np.float64]
    cls: NDArray[np.int64]
    return_number: NDArray[np.int64]
    number_of_returns: NDArray[np.int64]
    project: str = ""
    #: Each point's GPS time (EVAL_REPORT 178), None where a tile has none: read only to date
    #: the survey (:func:`basis.geo.lidar.flown_of`); the shell never uses it.
    t: NDArray[np.float64] | None = None

    @staticmethod
    def concat(parts: Sequence[ShellPoints], project: str = "") -> ShellPoints:
        if not parts:
            e = np.zeros(0)
            i = np.zeros(0, dtype=np.int64)
            return ShellPoints(e, e, e, i, i, i, project)
        times = [p.t for p in parts]
        return ShellPoints(
            np.concatenate([p.x for p in parts]),
            np.concatenate([p.y for p in parts]),
            np.concatenate([p.z for p in parts]),
            np.concatenate([p.cls for p in parts]),
            np.concatenate([p.return_number for p in parts]),
            np.concatenate([p.number_of_returns for p in parts]),
            project,
            None
            if any(t is None for t in times)
            else np.concatenate([t for t in times if t is not None]),
        )

    def within(self, box: Sequence[float]) -> ShellPoints:
        x0, y0, x1, y1 = box
        k = (self.x >= x0) & (self.x <= x1) & (self.y >= y0) & (self.y <= y1)
        return ShellPoints(
            self.x[k],
            self.y[k],
            self.z[k],
            self.cls[k],
            self.return_number[k],
            self.number_of_returns[k],
            self.project,
            None if self.t is None else self.t[k],
        )


def decode_laz_returns(data: bytes) -> ShellPoints:
    """One LAZ tile's coordinates, classes and return numbers (CPU: call on a thread)."""
    import laspy

    try:
        las = laspy.read(io.BytesIO(data))
    except Exception as exc:  # laspy raises several types for a bad file
        raise SourceError(E.GEO_LIDAR_UNREADABLE, f"a tile is not readable LAZ: {exc}") from exc
    return ShellPoints(
        np.asarray(las.x, dtype=np.float64),
        np.asarray(las.y, dtype=np.float64),
        np.asarray(las.z, dtype=np.float64),
        np.asarray(las.classification, dtype=np.int64),
        np.asarray(las.return_number, dtype=np.int64),
        np.asarray(las.number_of_returns, dtype=np.int64),
        t=lidar.gps_time(las),
    )


@dataclass(frozen=True, slots=True)
class PointsRead:
    points: ShellPoints
    project: str
    ept_url: str
    nodes: int
    bytes: int
    skipped: tuple[str, ...]


async def read_points(
    client: PoliteClient,
    lon: float,
    lat: float,
    box_lonlat: tuple[float, float, float, float],
    *,
    max_nodes: int,
    suffix_year: bool = False,
) -> PointsRead | None:
    """The points in the box from the newest 3DEP project that has any there, read as
    :func:`basis.geo.lidar.summarize` reads them (the same index, ranking, octree walk and
    client), with the return numbers kept. ``None`` when no project has a point in the box.
    ``suffix_year`` is :func:`basis.geo.lidar.rank_projects`'s."""
    features = await lidar.load_index(client)
    skipped: list[str] = []
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    box = (x0, y0, x1, y1)
    for project in lidar.rank_projects(features, lon, lat, suffix_year=suffix_year)[:MAX_PROJECTS]:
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
        nodes = await lidar.nodes_over(client, base, meta["bounds"], box, limit=max_nodes)
        parts: list[ShellPoints] = []
        size = 0
        for node in nodes:
            fetched = await client.get(f"{base}/ept-data/{node.key}.laz")
            size += len(fetched.content)
            tile = await asyncio.to_thread(decode_laz_returns, fetched.content)
            parts.append(tile.within(box))
        points = ShellPoints.concat(parts, name)
        if points.x.size > 0:
            return PointsRead(points, name, ept_url, len(nodes), size, tuple(skipped))
        skipped.append(name)
    return None


# ------------------------------------------------------------------ the result


@dataclass(frozen=True, slots=True)
class Plane:
    normal: tuple[float, float, float]  # unit, pointing up
    slope_deg: float
    points: int
    plan_m2: float  # the roof cells it covers


@dataclass(frozen=True, slots=True)
class Edge:
    start: tuple[float, float]  # ground metres east, north of the pin
    end: tuple[float, float]
    length_m: float
    kind: Literal["eave", "rake", "other", "unknown"]
    facing: str  # N, E, S or W: the outward normal's nearest compass side
    height_m: float | None = None  # the roof's median height within 1 m inside, above ground


@dataclass(frozen=True, slots=True)
class Shell:
    """What :func:`derive` could read. ``code`` is ``None`` when every part was drafted;
    otherwise the first refusal, and ``refusals`` lists each part's (part, code, reason)."""

    code: str | None
    classification: Literal["lidar", "own"] | None
    refusals: tuple[tuple[str, str, str], ...] = ()
    # The roof as flown (eaves included).
    roof_outline_m: tuple[tuple[float, float], ...] = ()
    roof_plan_m2: float | None = None
    roof_perimeter_m: float | None = None
    # The walls: the roof outline less the overhang.
    overhang_m: float | None = None
    wall_outline_m: tuple[tuple[float, float], ...] = ()
    wall_outline_lonlat: tuple[tuple[float, float], ...] = ()
    # The roof outline and each edge's ends in lon/lat, for drawing them as a draft
    # measurement (EVAL_REPORT 110); empty in a shell stored before them.
    roof_outline_lonlat: tuple[tuple[float, float], ...] = ()
    edges_lonlat: tuple[tuple[tuple[float, float], tuple[float, float]], ...] = ()
    footprint_m2: float | None = None
    perimeter_m: float | None = None
    long_side_m: float | None = None
    offset_method: Literal["mitre", "raster"] | None = None
    # Heights above the ground ring.
    ground_elevation_m: float | None = None
    eave_m: float | None = None  # the roof points' 5th percentile, as the lidar summary
    eave_main_m: float | None = None  # the eave edges' heights, median by length
    ridge_m: float | None = None
    stories_estimate: int | None = None
    # The roof.
    planes: tuple[Plane, ...] = ()
    roof_area_m2: float | None = None
    pitch_deg: float | None = None  # the planes' slope weighted by their plan area
    edges: tuple[Edge, ...] = ()
    gutter_m: float | None = None
    wall_face_m2: float | None = None
    # Diagnostics.
    building_points: int = 0
    grown_points: int = 0
    canopy_share: float | None = None
    reaches_box_edge: bool = False
    distance_m: float = 0.0
    # EVAL_REPORT 129: how the roof outline was drawn ("grid" also where the alpha shape was
    # asked for and could not be drawn), and the metres east and north the shell was moved by
    # to sit on the pin's datum.
    outline_method: str = "grid"
    datum_shift_m: tuple[float, float] = lidar.NO_SHIFT
    # EVAL_REPORT 154: the building's points were kept to a footprint on record, and the
    # metres east and north that footprint was moved by to sit on the roof the lidar saw.
    kept_to_footprint: bool = False
    footprint_moved_m: tuple[float, float] = (0.0, 0.0)
    # EVAL_REPORT 201: the area of the cells' own outline (the grid outline), whichever outline
    # was drawn. :func:`derive_kept` reads it; :func:`as_record` does not store it.
    cells_outline_m2: float | None = None


# ------------------------------------------------------------------ geometry helpers


def ring_area(ring: Sequence[tuple[float, float]]) -> float:
    """The shoelace area, positive for a counter-clockwise ring."""
    p = np.asarray(ring, dtype=np.float64)
    if len(p) < 3:
        return 0.0
    x, y = p[:, 0], p[:, 1]
    return float(0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def ring_perimeter(ring: Sequence[tuple[float, float]]) -> float:
    p = np.asarray(ring, dtype=np.float64)
    if len(p) < 2:
        return 0.0
    return float(np.hypot(*(np.roll(p, -1, axis=0) - p).T).sum())


def long_side(ring: Sequence[tuple[float, float]]) -> float:
    """The longer side of the ring's minimum-area enclosing rectangle (rotating calipers over
    the convex hull's edges, H. Freeman and R. Shapira, 1975)."""
    from scipy.spatial import ConvexHull

    p = np.asarray(ring, dtype=np.float64)
    hull = p[ConvexHull(p).vertices]
    best_area, best_long = math.inf, 0.0
    for k in range(len(hull)):
        d = hull[(k + 1) % len(hull)] - hull[k]
        length = math.hypot(d[0], d[1])
        if length == 0:
            continue
        u = d / length
        v = np.array([-u[1], u[0]])
        a, b = hull @ u, hull @ v
        w, h = float(a.max() - a.min()), float(b.max() - b.min())
        if w * h < best_area:
            best_area, best_long = w * h, max(w, h)
    return best_long


def offset_inward_mitre(
    ring: Sequence[tuple[float, float]], d: float
) -> list[tuple[float, float]] | None:
    """The counter-clockwise ring with every edge moved ``d`` to its left (inward) and the
    corners mitred; ``None`` when an edge would turn round (it is shorter than the two corners
    take off it) or the result is not simple."""
    from basis.domain.traced import ring_problem

    p = np.asarray(ring, dtype=np.float64)
    n = len(p)
    if n < 3:
        return None
    if d == 0:
        return [(float(x), float(y)) for x, y in p]
    seg = np.roll(p, -1, axis=0) - p
    length = np.hypot(seg[:, 0], seg[:, 1])
    if bool((length == 0).any()):
        return None
    t = seg / length[:, None]
    inward = np.column_stack([-t[:, 1], t[:, 0]])
    out: list[tuple[float, float]] = []
    for k in range(n):
        a_dir, a_pt = t[k - 1], p[k - 1] + d * inward[k - 1]
        b_dir, b_pt = t[k], p[k] + d * inward[k]
        cross = a_dir[0] * b_dir[1] - a_dir[1] * b_dir[0]
        if abs(cross) < 1e-9:
            q = p[k] + d * inward[k]
        else:
            diff = b_pt - a_pt
            s = (diff[0] * b_dir[1] - diff[1] * b_dir[0]) / cross
            q = a_pt + s * a_dir
        out.append((float(q[0]), float(q[1])))
    o = np.asarray(out)
    oseg = np.roll(o, -1, axis=0) - o
    if bool(((oseg * seg).sum(axis=1) <= 0).any()):
        return None
    if ring_problem(out) is not None or ring_area(out) <= 0:
        return None
    return out


def offset_inward_raster(
    ring: Sequence[tuple[float, float]], d: float, *, cell: float = FINE_CELL_M
) -> list[tuple[float, float]] | None:
    """The ring moved ``d`` inward on a ``cell`` raster: the cells whose centre is inside the
    ring and more than ``d`` from outside, traced and simplified at one cell's diagonal (the
    largest part only). For rings the mitred offset folds."""
    from scipy import ndimage

    p = np.asarray(ring, dtype=np.float64)
    lo = p.min(axis=0) - 2 * cell
    hi = p.max(axis=0) + 2 * cell
    nx, ny = (np.ceil((hi - lo) / cell).astype(int)) + 1
    ii, jj = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
    centres = np.column_stack(
        [(ii.ravel() + 0.5) * cell + lo[0], (jj.ravel() + 0.5) * cell + lo[1]]
    )
    inside = points_in_ring(centres, p).reshape(nx, ny)
    dist = ndimage.distance_transform_edt(inside) * cell
    keep = dist > d
    labels, count = ndimage.label(keep)
    if count == 0:
        return None
    sizes = ndimage.sum(keep, labels, range(1, count + 1))
    mask = labels == (int(np.argmax(sizes)) + 1)
    mask = ndimage.binary_fill_holes(mask)
    corners = lidar.trace_outline(mask)
    if len(corners) < 3:
        return None
    metres = [(lo[0] + i * cell, lo[1] + j * cell) for i, j in corners]
    simple = lidar.simplify_ring(metres, cell * math.sqrt(2))
    return simple if len(simple) >= 3 else None


def points_in_ring(q: NDArray[np.float64], ring: NDArray[np.float64]) -> NDArray[np.bool_]:
    """Even-odd test of every point of ``q`` against the ring (vectorized over the points)."""
    inside = np.zeros(len(q), dtype=bool)
    x, y = q[:, 0], q[:, 1]
    n = len(ring)
    for k in range(n):
        (x1, y1), (x2, y2) = ring[k], ring[(k + 1) % n]
        if y1 == y2:
            continue
        crosses = (y1 > y) != (y2 > y)
        at = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
        inside ^= crosses & (x < at)
    return inside


def _facing(nx: float, ny: float) -> str:
    angle = math.degrees(math.atan2(nx, ny)) % 360.0  # bearing of the outward normal
    return "NESW"[int(((angle + 45.0) % 360.0) // 90.0)]


# ------------------------------------------------------------------ the points' features


def local_normals(
    e: NDArray[np.float64], n: NDArray[np.float64], z: NDArray[np.float64], k: int = PLANAR_K
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """Per point: the unit normal (pointing up) of the plane through its ``k`` nearest
    neighbours (itself included), the neighbours' standard deviation from that plane (the
    square root of the covariance's smallest eigenvalue) and the horizontal reach of the
    neighbourhood (the farthest neighbour)."""
    from scipy.spatial import cKDTree

    pts = np.column_stack([e, n, z])
    count = len(pts)
    if count < 3:
        return np.zeros((count, 3)), np.full(count, np.inf), np.full(count, np.inf)
    kk = min(k, count)
    dist, idx = cKDTree(pts).query(pts, k=kk)
    nb = pts[idx]  # (N, k, 3)
    centred = nb - nb.mean(axis=1, keepdims=True)
    cov = np.einsum("nki,nkj->nij", centred, centred) / kk
    values, vectors = np.linalg.eigh(cov)
    normal = vectors[:, :, 0]
    normal = normal * np.where(normal[:, 2:3] < 0, -1.0, 1.0)
    std = np.sqrt(np.clip(values[:, 0], 0.0, None))
    reach = np.hypot(nb[:, :, 0] - e[:, None], nb[:, :, 1] - n[:, None]).max(axis=1)
    return normal, std, reach


def ground_surface(
    e: NDArray[np.float64],
    n: NDArray[np.float64],
    z: NDArray[np.float64],
    west: float,
    south: float,
    nx: int,
    ny: int,
) -> NDArray[np.float64]:
    """The ground's height on ``GROUND_CELL_M`` cells: each cell's mean ground point, an empty
    cell taking its nearest non-empty cell's value."""
    from scipy import ndimage

    i = np.clip(((e - west) / GROUND_CELL_M).astype(np.int64), 0, nx - 1)
    j = np.clip(((n - south) / GROUND_CELL_M).astype(np.int64), 0, ny - 1)
    flat = i * ny + j
    total = np.bincount(flat, weights=z, minlength=nx * ny)
    count = np.bincount(flat, minlength=nx * ny)
    grid = np.where(count > 0, total / np.maximum(count, 1), np.nan).reshape(nx, ny)
    empty = np.isnan(grid)
    if empty.all():
        return grid
    _, (ii, jj) = ndimage.distance_transform_edt(empty, return_indices=True)
    return np.asarray(grid[ii, jj], dtype=np.float64)


def old_scheme_classes(cls: NDArray[np.int64], hag: NDArray[np.float64]) -> frozenset[int]:
    """The classes of ``NOT_ROOF`` that this area's project uses for real returns (the
    constants above have the rule and its source). Empty for a project on the LAS 1.4 table."""
    total = int(cls.size)
    if total == 0:
        return frozenset()
    found: set[int] = set()
    if int((cls == 17).sum()) >= OLD_OVERLAP_SHARE * total:
        found |= OLD_CLASSES
    noise = cls == OLD_NOISE_CLASS
    count = int(noise.sum())
    if count >= OLD_NOISE_SHARE * total:
        below = int((hag[noise] < OLD_NOISE_BELOW_M).sum())
        if below <= OLD_NOISE_BELOW_SHARE * count:
            found.add(OLD_NOISE_CLASS)
    return frozenset(found)


@dataclass(frozen=True, slots=True)
class OwnClasses:
    """The own classification of every point: ``roof`` (planar, the returns rule met),
    ``above`` (a class that may be roof, at least ``MIN_HEIGHT_M`` above the ground: the points
    a roof edge may be grown back from) and ``hag`` (height above the ground surface)."""

    roof: NDArray[np.bool_]
    above: NDArray[np.bool_]
    hag: NDArray[np.float64]


def own_roof_points(
    e: NDArray[np.float64],
    n: NDArray[np.float64],
    z: NDArray[np.float64],
    cls: NDArray[np.int64],
    return_number: NDArray[np.int64] | None = None,
    number_of_returns: NDArray[np.int64] | None = None,
    *,
    west: float,
    south: float,
    width: float,
    height: float,
    planar_std_m: float = PLANAR_STD_M,
    returns: Returns = RETURNS,
    old_classes: OldClasses = "off",
) -> OwnClasses | None:
    """The points classified roof here (step 1 of the module docstring), or ``None`` when the
    project has no ground class to measure heights from. ``old_classes="read"`` lets the
    classes an old project uses for real returns be roof (:func:`old_scheme_classes`)."""
    is_g = cls == lidar.GROUND
    if not is_g.any():
        return None
    gx = max(1, math.ceil(width / GROUND_CELL_M))
    gy = max(1, math.ceil(height / GROUND_CELL_M))
    ground = ground_surface(e[is_g], n[is_g], z[is_g], west, south, gx, gy)
    gi = np.clip(((e - west) / GROUND_CELL_M).astype(np.int64), 0, gx - 1)
    gj = np.clip(((n - south) / GROUND_CELL_M).astype(np.int64), 0, gy - 1)
    hag = z - ground[gi, gj]
    not_roof = NOT_ROOF - old_scheme_classes(cls, hag) if old_classes != "off" else NOT_ROOF
    above = ~np.isin(cls, sorted(not_roof)) & (hag >= MIN_HEIGHT_M)
    candidate = above.copy()
    if (
        returns != "any"
        and return_number is not None
        and number_of_returns is not None
        and bool((number_of_returns > 0).any())
    ):
        # A pulse that came back more than once went through something (leaves, a roof's
        # edge): 77 to 88 % of class-6 points are single returns and 1 to 2 % of vegetation
        # points (EVAL_REPORT 105.2). Under a tree the roof is the last return of such a pulse.
        keep = number_of_returns == 1
        if returns == "single_or_last":
            keep |= return_number == number_of_returns
        candidate &= keep
    roof = np.zeros(len(e), dtype=bool)
    idx = np.nonzero(candidate)[0]
    if idx.size >= 3:
        normal, std, reach = local_normals(e[idx], n[idx], z[idx])
        slope = np.degrees(np.arccos(np.clip(normal[:, 2], -1.0, 1.0)))
        planar = (std <= planar_std_m) & (reach <= PLANAR_REACH_M) & (slope <= MAX_ROOF_SLOPE_DEG)
        roof[idx[planar]] = True
    return OwnClasses(roof, above, hag)


# ------------------------------------------------------------------ roof planes


def fit_planes(
    pts: NDArray[np.float64], normals: NDArray[np.float64], seed: int = RANSAC_SEED
) -> tuple[list[tuple[NDArray[np.float64], float]], NDArray[np.int64]]:
    """Sequential RANSAC with a normal check (step 5): the planes as (unit normal up, offset)
    with ``normal . p = offset``, and each point's plane index (-1: none). ``seed`` is the
    sampler's (the default is the shell as it was; a re-read fits with its own)."""
    rng = np.random.default_rng(seed)
    label = np.full(len(pts), -1, dtype=np.int64)
    planes: list[tuple[NDArray[np.float64], float]] = []
    cos_tol = math.cos(math.radians(PLANE_NORMAL_DEG))
    free = np.nonzero(label < 0)[0]
    while free.size >= MIN_PLANE_POINTS and len(planes) < MAX_PLANES:
        sub, sn = pts[free], normals[free]
        best: NDArray[np.bool_] | None = None
        best_count = 0
        for _ in range(RANSAC_ITERATIONS):
            a, b, c = sub[rng.choice(len(sub), 3, replace=False)]
            normal = np.cross(b - a, c - a)
            norm = float(np.linalg.norm(normal))
            if norm < 1e-9:
                continue
            normal = normal / norm
            if normal[2] < 0:
                normal = -normal
            inl = (np.abs((sub - a) @ normal) <= PLANE_DISTANCE_M) & (sn @ normal >= cos_tol)
            count = int(inl.sum())
            if count > best_count:
                best, best_count = inl, count
        if best is None or best_count < MIN_PLANE_POINTS:
            break
        # Refit by least squares (the smallest principal axis of the inliers), take its
        # inliers again with the same tests.
        normal, offset = _pca_plane(sub[best])
        inl = (np.abs(sub @ normal - offset) <= PLANE_DISTANCE_M) & (sn @ normal >= cos_tol)
        if int(inl.sum()) < MIN_PLANE_POINTS:
            break
        normal, offset = _pca_plane(sub[inl])
        label[free[inl]] = len(planes)
        planes.append((normal, offset))
        free = np.nonzero(label < 0)[0]
    return planes, label


def plane_slope_deg(normal: NDArray[np.float64] | Sequence[float]) -> float:
    """A plane's slope from the horizontal, in degrees, from its unit normal."""
    return math.degrees(math.acos(min(1.0, abs(float(normal[2])))))


def drop_wall_planes(
    planes: list[tuple[NDArray[np.float64], float]],
    label: NDArray[np.int64],
    wall_deg: float = WALL_ANGLE_DEG,
) -> tuple[list[tuple[NDArray[np.float64], float]], NDArray[np.int64]]:
    """The planes that are roof, and each point's index among them: a plane steeper than
    ``wall_deg`` is left out and its points belong to no plane, as a point no plane was fitted
    to (established practice classes a plane by its angle before using it: EVAL_REPORT 150.1).
    With no such plane the planes and the labels come back as they are, the same objects."""
    roof = [q for q, (normal, _) in enumerate(planes) if plane_slope_deg(normal) <= wall_deg]
    if len(roof) == len(planes):
        return planes, label
    index = np.full(len(planes), -1, dtype=np.int64)
    index[roof] = np.arange(len(roof), dtype=np.int64)
    out = label.copy()
    has = out >= 0
    out[has] = index[out[has]]
    return [planes[q] for q in roof], out


def _pca_plane(p: NDArray[np.float64]) -> tuple[NDArray[np.float64], float]:
    centre = p.mean(axis=0)
    _, vectors = np.linalg.eigh(np.cov((p - centre).T))
    normal = vectors[:, 0]
    if normal[2] < 0:
        normal = -normal
    return normal, float(normal @ centre)


# ------------------------------------------------------------------ derive


def _disk(radius: int) -> NDArray[np.bool_]:
    r = np.arange(-radius, radius + 1)
    return np.asarray((r[:, None] ** 2 + r[None, :] ** 2) <= radius * radius)


def split_necks(
    mask: NDArray[np.bool_], pin: tuple[int, int], radius: int, *, pieces: Pieces = "all"
) -> NDArray[np.bool_]:
    """The part of ``mask`` that belongs to the pin when parts joined only by a neck narrower
    than about ``2 * radius`` cells are told apart: the mask is eroded by a disk of ``radius``
    cells, every cell of the mask goes to the nearest eroded part, and the pin's part (the
    eroded part nearest the pin) is kept. A building with no such neck comes back whole: its
    thin parts (a porch roof along a wall) go to the one eroded part beside them. Two roofs a
    closing bridged across a gap (EVAL_REPORT 105.2: a neighbour 1 m away) are told apart.

    "Nearest" is the straight-line distance, so the pin's part can come back in more than one
    piece: cells of the mask on the far side of another part that happen to lie nearer the
    pin's eroded part. ``pieces="all"`` returns them all, as before (the outline is then drawn
    round only one of them, EVAL_REPORT 130.4); ``"one"`` returns the piece that holds the
    pin's eroded part and leaves the others out (EVAL_REPORT 131.1)."""
    from scipy import ndimage

    if radius <= 0:
        return mask
    eroded = ndimage.binary_erosion(mask, structure=_disk(radius), border_value=0)
    labels, count = ndimage.label(eroded)
    if count <= 1:
        return mask
    _, (ii, jj) = ndimage.distance_transform_edt(labels == 0, return_indices=True)
    nearest = labels[ii, jj]
    own = nearest[pin]
    part = np.asarray(mask & (nearest == own))
    if pieces == "all":
        return part
    # The eroded part is one 4-connected region (a label) inside ``part``: every cell of it
    # is at distance 0 from itself, so the piece any one of its cells is in holds all of it.
    joined, parts = ndimage.label(part)
    if parts <= 1:
        return part
    ci, cj = np.nonzero(labels == own)
    return np.asarray(joined == joined[ci[0], cj[0]])


def footprint_cells(
    ring_lonlat: Sequence[Sequence[float]],
    pin_mercator: tuple[float, float],
    k: float,
    *,
    west: float,
    south: float,
    nx: int,
    ny: int,
) -> NDArray[np.bool_] | None:
    """The 0.5 m cells whose centre is inside a footprint (``[lon, lat]`` corners, WGS 84), on
    :func:`derive`'s grid (``west``, ``south``: the grid's corner in metres east and north of
    the pin; ``k``: the Mercator scale at the pin). ``None`` for a ring of under three corners
    or one that holds no cell of the grid."""
    corners = [c for c in ring_lonlat if len(c) >= 2]
    if len(corners) < 3:
        return None
    ring = np.array(
        [
            ((x - pin_mercator[0]) * k, (y - pin_mercator[1]) * k)
            for x, y in (to_mercator(float(c[0]), float(c[1])) for c in corners)
        ]
    )
    xs = west + (np.arange(nx) + 0.5) * CELL_M
    ys = south + (np.arange(ny) + 0.5) * CELL_M
    inside = np.zeros((nx, ny), dtype=bool)
    # Only the cells of the ring's own bounding box are tested: a grown area is 400 cells wide.
    i0, i1 = (int(v) for v in np.searchsorted(xs, [ring[:, 0].min(), ring[:, 0].max()]))
    j0, j1 = (int(v) for v in np.searchsorted(ys, [ring[:, 1].min(), ring[:, 1].max()]))
    if i1 > i0 and j1 > j0:
        gx, gy = np.meshgrid(xs[i0:i1], ys[j0:j1], indexing="ij")
        hit = points_in_ring(np.column_stack([gx.ravel(), gy.ravel()]), ring)
        inside[i0:i1, j0:j1] = hit.reshape(gx.shape)
    return inside if inside.any() else None


def shift_cells(mask: NDArray[np.bool_], di: int, dj: int) -> NDArray[np.bool_]:
    """``mask`` moved ``di`` cells east and ``dj`` north; what leaves the grid is lost."""
    out = np.zeros_like(mask)
    nx, ny = mask.shape
    if abs(di) >= nx or abs(dj) >= ny:
        return out
    out[max(di, 0) : nx + min(di, 0), max(dj, 0) : ny + min(dj, 0)] = mask[
        max(-di, 0) : nx + min(-di, 0), max(-dj, 0) : ny + min(-dj, 0)
    ]
    return out


def _rim(mask: NDArray[np.bool_]) -> NDArray[np.bool_]:
    from scipy import ndimage

    return np.asarray(mask & ~ndimage.binary_erosion(mask, border_value=0))


def align_cells(
    footprint: NDArray[np.bool_],
    roof: NDArray[np.bool_],
    reach: int,
    by: KeepAlign = "edges",
) -> tuple[int, int]:
    """How many cells east and north to move a footprint's cells so they sit on the roof the
    lidar saw, searched ``reach`` cells each way (EVAL_REPORT 154: a footprint drawn from an
    aerial picture sits where the roof leans in that picture, metres from the walls).
    ``edges``: the move that puts most of the footprint's rim, one cell thick each way, on
    the roof's rim; a side where a tree or another roof is joined has no rim to match, the
    free sides place it. ``overlap``: the move that covers most roof cells. ``clear``: that
    move, and only when it covers more than the footprint does where it is drawn by
    :data:`KEEP_CLEAR_GAIN` of the footprint's cells. Of moves within 1 % of the best the
    shortest is taken, so a footprint that fits where it is stays."""
    from scipy import ndimage

    if reach <= 0 or by == "off" or not roof.any():
        return 0, 0
    ii, jj = np.nonzero(footprint)
    i0, i1 = max(int(ii.min()) - reach - 2, 0), int(ii.max()) + reach + 3
    j0, j1 = max(int(jj.min()) - reach - 2, 0), int(jj.max()) + reach + 3
    foot, seen = footprint[i0:i1, j0:j1], roof[i0:i1, j0:j1]
    # The roof as cells, closed and filled as the building's own mask is.
    whole = np.asarray(
        ndimage.binary_fill_holes(
            ndimage.binary_closing(seen, structure=np.ones((3, 3)), border_value=0)
        )
    )
    if by == "edges":
        a = np.asarray(ndimage.binary_dilation(_rim(foot), structure=np.ones((3, 3))))
        b = _rim(whole)
    else:
        a, b = foot, whole
    scores: list[tuple[int, int, int, int]] = []
    for di in range(-reach, reach + 1):
        for dj in range(-reach, reach + 1):
            scores.append((int((shift_cells(a, di, dj) & b).sum()), di * di + dj * dj, di, dj))
    best = max(score for score, _, _, _ in scores)
    if best <= 0:
        return 0, 0
    if by == "clear":
        here = next(score for score, far, _, _ in scores if far == 0)
        if best - here < KEEP_CLEAR_GAIN * int(foot.sum()):
            return 0, 0
    _, _, di, dj = min(
        (far, -score, di, dj) for score, far, di, dj in scores if score >= 0.99 * best
    )
    return di, dj


def _grid_component(
    e: NDArray[np.float64],
    n: NDArray[np.float64],
    *,
    west: float,
    south: float,
    nx: int,
    ny: int,
    neck_cells: int,
    pieces: Pieces = "all",
) -> tuple[NDArray[np.bool_], float] | None:
    """The 0.5 m mask of the building under the pin (or the nearest within
    ``lidar.BUILDING_SEARCH_M``), closed once and hole-filled exactly as
    :func:`basis.geo.lidar.measure` does, cut at necks (:func:`split_necks`), and its distance
    from the pin."""
    from scipy import ndimage

    if e.size == 0:
        return None
    i = np.clip(((e - west) / CELL_M).astype(np.int64), 0, nx - 1)
    j = np.clip(((n - south) / CELL_M).astype(np.int64), 0, ny - 1)
    grid = np.zeros((nx, ny), dtype=bool)
    grid[i, j] = True
    grid = ndimage.binary_closing(grid, structure=np.ones((3, 3)), border_value=0)
    grid = ndimage.binary_fill_holes(grid)
    labels, count = ndimage.label(grid)
    if count == 0:
        return None
    pi = min(max(int((0.0 - west) / CELL_M), 0), nx - 1)
    pj = min(max(int((0.0 - south) / CELL_M), 0), ny - 1)
    label = int(labels[pi, pj])
    distance = 0.0
    if label == 0:
        ii, jj = np.nonzero(labels)
        d = np.hypot((ii + 0.5) * CELL_M + west, (jj + 0.5) * CELL_M + south)
        nearest = int(np.argmin(d))
        distance = float(d[nearest])
        if distance > lidar.BUILDING_SEARCH_M:
            return None
        label = int(labels[ii[nearest], jj[nearest]])
        pi, pj = int(ii[nearest]), int(jj[nearest])
    mask = split_necks(labels == label, (pi, pj), neck_cells, pieces=pieces)
    return mask, distance


def _planes_on(
    pts: NDArray[np.float64],
    seed: int = RANSAC_SEED,
    wall_planes: WallPlanes = "keep",
    wall_angle_deg: float = WALL_ANGLE_DEG,
) -> tuple[list[tuple[NDArray[np.float64], float]], NDArray[np.int64]]:
    if len(pts) < MIN_PLANE_POINTS:
        return [], np.full(len(pts), -1, dtype=np.int64)
    normals, _, _ = local_normals(pts[:, 0], pts[:, 1], pts[:, 2])
    planes, label = fit_planes(pts, normals, seed)
    if wall_planes == "drop":
        return drop_wall_planes(planes, label, wall_angle_deg)
    return planes, label


@dataclass(slots=True)
class Seen:
    """What :func:`derive` worked on, for the step pictures (:mod:`basis.geo.step_pictures`,
    EVAL_REPORT 170): filled only when a caller passes one, and never read by the shell
    itself. Every per-point array is over the points inside the area read, in the order
    :func:`derive` keeps them; ``east``/``north`` are ground metres east and north of the pin,
    as the outlines are.

    ``candidates``: step 1's roof points before the building under the pin was chosen (the
    project's building class, or the own classification); ``roof``: the roof points the
    building was found in (grown back at the edge); ``building``: those of them in the
    building's cells; ``hag``: the height above the ground surface, where the own
    classification measured it; ``classification``: which step 1 used; ``plane``: the roof
    plane each point was fitted to, its place in the shell's ``planes`` (-1: no plane, or not
    one of the building's points)."""

    east: NDArray[np.float64] | None = None
    north: NDArray[np.float64] | None = None
    z: NDArray[np.float64] | None = None
    cls: NDArray[np.int64] | None = None
    candidates: NDArray[np.bool_] | None = None
    roof: NDArray[np.bool_] | None = None
    building: NDArray[np.bool_] | None = None
    hag: NDArray[np.float64] | None = None
    classification: str | None = None
    plane: NDArray[np.int64] | None = None


def derive(
    points: ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    classification: Classification = "auto",
    overhang_m: float = OVERHANG_PRIOR_M,
    planar_std_m: float = PLANAR_STD_M,
    returns: Returns = RETURNS,
    neck_m: float = NECK_M,
    grow_edges: bool = True,
    shift_m: tuple[float, float] = lidar.NO_SHIFT,
    outline: lidar.OutlineMethod = "grid",
    pieces: Pieces = "all",
    old_classes: OldClasses = "off",
    plane_seed: int = RANSAC_SEED,
    wall_planes: WallPlanes = "keep",
    wall_angle_deg: float = WALL_ANGLE_DEG,
    keep_to: Sequence[Sequence[float]] | None = None,
    keep_margin_m: float = KEEP_MARGIN_M,
    keep_align: KeepAlign = "off",
    keep_align_m: float = KEEP_ALIGN_M,
    seen: Seen | None = None,
) -> Shell:
    """The shell of the building under the pin (the module docstring has the steps).

    ``box`` is the area read in Mercator (xmin, ymin, xmax, ymax), as
    :func:`basis.geo.lidar.measure` takes it. ``classification``: ``lidar`` uses class 6 only,
    ``own`` classifies the points here even where the project has class 6 (to compare), and
    ``auto`` uses class 6 when it finds the building and classifies here otherwise. The other
    keywords are the settings EVAL_REPORT 105 compared (their defaults are its choices), and
    ``shift_m`` and ``outline`` (EVAL_REPORT 129; the defaults are the shell as it was): the
    metres east and north that put the tiles' points on the pin's datum
    (:func:`basis.geo.datum.lidar_shift_m`), and how the roof outline is drawn. ``pieces``
    (EVAL_REPORT 131.1; the default is the shell as it was): ``one`` keeps the roof to one
    connected piece after the neck split (:func:`split_necks`). ``old_classes`` (EVAL_REPORT
    134; the default is the shell as it was): ``read`` lets the own classification take a roof
    from the classes an old project keeps real returns in (:func:`old_scheme_classes`).
    ``plane_seed`` is the plane fit's sampler seed (:func:`fit_planes`; the default is the
    shell as it was): :func:`reread_wall_height` reads the same points again with others.
    ``wall_planes`` (EVAL_REPORT 150; the default is the shell as it was): ``drop`` leaves a
    fitted plane steeper than :data:`WALL_ANGLE_DEG` out of the roof's planes, where the roof's
    edge is grown and where its area, pitch and eaves are read (:func:`drop_wall_planes`);
    ``wall_angle_deg`` is that angle (the product never passes it: section 150 compared 60,
    72.5 and 80). ``keep_to`` (EVAL_REPORT 154; the default is the shell as it was): a
    building footprint on record, ``[lon, lat]`` corners; only points inside it or within
    ``keep_margin_m`` of it can be the building's (:func:`footprint_cells`), so a tree or a
    neighbour's roof joined to this one is left out; ``keep_align`` first moves the footprint
    up to ``keep_align_m`` onto the roof the lidar saw (:func:`align_cells`). A footprint that
    holds no cell of the area read keeps nothing out. ``seen`` (EVAL_REPORT 170): a
    :class:`Seen` to fill with what the steps worked on; the shell is the same with or
    without it."""
    from scipy import ndimage

    if overhang_m < 0:
        raise ValueError("the overhang cannot be negative")
    refusals: list[tuple[str, str, str]] = []
    k = math.cos(math.radians(lat))
    xmin, ymin, xmax, ymax = box
    inside = (points.x >= xmin) & (points.x <= xmax) & (points.y >= ymin) & (points.y <= ymax)
    x, y, z, cls = points.x[inside], points.y[inside], points.z[inside], points.cls[inside]
    rn, nr = points.return_number[inside], points.number_of_returns[inside]
    # (cx, cy) is the pin on WGS 84: where the outlines are placed. (px, py) is the same spot
    # in the points' frame: everything is measured east and north of it. With no shift they
    # are one point.
    cx, cy = to_mercator(lon, lat)
    px, py = cx - shift_m[0] / k, cy - shift_m[1] / k
    east, north = (x - px) * k, (y - py) * k
    west_m, south_m = (xmin - px) * k, (ymin - py) * k
    width, height = (xmax - xmin) * k, (ymax - ymin) * k
    if seen is not None:
        seen.east, seen.north, seen.z, seen.cls = east, north, z, cls
    nx = max(1, math.ceil(width / CELL_M))
    ny = max(1, math.ceil(height / CELL_M))
    neck_cells = int(round(neck_m / CELL_M))
    placed = (float(shift_m[0]), float(shift_m[1]))

    def component(sel: NDArray[np.bool_]) -> tuple[NDArray[np.bool_], float] | None:
        if not sel.any():
            return None
        return _grid_component(
            east[sel],
            north[sel],
            west=west_m,
            south=south_m,
            nx=nx,
            ny=ny,
            neck_cells=neck_cells,
            pieces=pieces,
        )

    def refuse(code: str, reason: str) -> Shell:
        return Shell(code, None, (("building", code, reason),))

    if east.size == 0:
        return refuse(E.GEO_SHELL_NO_BUILDING, "no lidar point in the area read")
    ci = np.clip(((east - west_m) / CELL_M).astype(np.int64), 0, nx - 1)
    cj = np.clip(((north - south_m) / CELL_M).astype(np.int64), 0, ny - 1)
    on_record = (
        None
        if keep_to is None
        else footprint_cells(keep_to, (cx, cy), k, west=west_m, south=south_m, nx=nx, ny=ny)
    )
    moved = (0.0, 0.0)

    def in_footprint(candidates: NDArray[np.bool_]) -> NDArray[np.bool_] | None:
        """Which points lie in the footprint on record, moved onto ``candidates`` and widened
        by the margin; ``None`` when no footprint keeps anything out."""
        nonlocal moved
        if on_record is None:
            return None
        allowed = on_record
        if keep_align != "off":
            seen = np.zeros((nx, ny), dtype=bool)
            seen[ci[candidates], cj[candidates]] = True
            di, dj = align_cells(allowed, seen, int(round(keep_align_m / CELL_M)), keep_align)
            allowed, moved = shift_cells(allowed, di, dj), (di * CELL_M, dj * CELL_M)
        widen = int(round(keep_margin_m / CELL_M))
        if widen > 0:
            allowed = ndimage.binary_dilation(allowed, structure=_disk(widen))
        return np.asarray(allowed[ci, cj])

    kept: NDArray[np.bool_] | None = None

    # Step 1: the building's points.
    chosen: Literal["lidar", "own"] | None = None
    roof_pts: NDArray[np.bool_] | None = None
    found: tuple[NDArray[np.bool_], float] | None = None
    grown = 0
    if classification in ("auto", "lidar"):
        is_b = cls == lidar.BUILDING
        kept = in_footprint(is_b)
        if kept is not None:
            is_b = is_b & kept
        found = component(is_b)
        if seen is not None:
            seen.candidates, seen.classification = is_b, "lidar"
        if found is not None:
            chosen, roof_pts = "lidar", is_b
    if found is None and classification in ("auto", "own"):
        own = own_roof_points(
            east,
            north,
            z,
            cls,
            rn,
            nr,
            west=west_m,
            south=south_m,
            width=width,
            height=height,
            planar_std_m=planar_std_m,
            returns=returns,
            old_classes=old_classes,
        )
        if own is None:
            return refuse(
                E.GEO_SHELL_NO_GROUND,
                "the project has no ground-classified points to measure heights from",
            )
        kept = in_footprint(own.roof)
        own_roof = own.roof if kept is None else own.roof & kept
        found = component(own_roof)
        if seen is not None:
            seen.candidates, seen.hag, seen.classification = own_roof, own.hag, "own"
        if found is not None:
            chosen, roof_pts = "own", own_roof
            if grow_edges:
                # The roof's edge is where a pulse hits the eave and the ground (two returns),
                # so the returns rule drops it: grow it back from the points above the ground
                # within GROW_M of the roof that lie on the plane of the roof cell nearest them
                # (EVAL_REPORT 105.2). A tree beside the roof is not on its planes.
                seed_mask = found[0]
                seed = own_roof & seed_mask[ci, cj]
                pts0 = np.column_stack([east[seed], north[seed], z[seed]])
                planes0, plane_of0 = _planes_on(pts0, plane_seed, wall_planes, wall_angle_deg)
                if planes0:
                    cells0 = _cell_planes(seed_mask, ci[seed], cj[seed], plane_of0, len(planes0))
                    zone = ndimage.binary_dilation(
                        seed_mask, iterations=int(round(GROW_M / CELL_M))
                    )
                    near = own.above & ~own_roof & zone[ci, cj]
                    if kept is not None:
                        near = near & kept
                    idx = np.nonzero(near)[0]
                    if idx.size:
                        _, (ii, jj) = ndimage.distance_transform_edt(
                            cells0 < 0, return_indices=True
                        )
                        q = cells0[ii[ci[idx], cj[idx]], jj[ci[idx], cj[idx]]]
                        normal = np.array([planes0[int(v)][0] for v in q])
                        offset = np.array([planes0[int(v)][1] for v in q])
                        p3 = np.column_stack([east[idx], north[idx], z[idx]])
                        on_plane = np.abs((p3 * normal).sum(axis=1) - offset) <= PLANE_DISTANCE_M
                        add = np.zeros(len(east), dtype=bool)
                        add[idx[on_plane]] = True
                        grown = int(add.sum())
                        if grown:
                            regrown = component(own_roof | add)
                            if regrown is not None:
                                found, roof_pts = regrown, own_roof | add
    if found is None or roof_pts is None or chosen is None:
        return refuse(
            E.GEO_SHELL_NO_BUILDING,
            "no building points under the pin or within "
            f"{lidar.BUILDING_SEARCH_M:g} m of it"
            + (" (the project has no building class)" if not (cls == lidar.BUILDING).any() else ""),
        )
    mask, distance = found
    if seen is not None:
        seen.roof, seen.building, seen.classification = roof_pts, roof_pts & mask[ci, cj], chosen
    plan_m2 = float(mask.sum()) * CELL_M * CELL_M
    if plan_m2 < MIN_FOOTPRINT_M2:
        return refuse(
            E.GEO_SHELL_NO_BUILDING,
            f"the building found covers {plan_m2:.1f} m2, under {MIN_FOOTPRINT_M2:g} m2",
        )
    m = lidar.EDGE_CELLS
    reaches_edge = bool(
        mask[:m, :].any() or mask[-m:, :].any() or mask[:, :m].any() or mask[:, -m:].any()
    )

    # Step 4: heights above the ground ring.
    on = roof_pts & mask[ci, cj]
    near_ring = ndimage.binary_dilation(mask, iterations=int(lidar.GROUND_RING_M[1] / CELL_M))
    close_ring = ndimage.binary_dilation(mask, iterations=int(lidar.GROUND_RING_M[0] / CELL_M))
    ring = near_ring & ~close_ring
    is_g = (cls == lidar.GROUND) & ring[ci, cj]
    if not is_g.any():
        return refuse(
            E.GEO_SHELL_NO_GROUND,
            "no ground-classified points 2 to 15 m around the building",
        )
    ground = float(np.median(z[is_g]))
    bz = z[on]
    eave = float(np.percentile(bz, lidar.EAVE_PERCENTILE)) - ground
    ridge = float(np.percentile(bz, lidar.PEAK_PERCENTILE)) - ground

    # Step 2: the roof outline, in ground metres east and north of the pin.
    from basis.domain.traced import ring_problem

    corners = lidar.trace_outline(mask)
    metres = [(west_m + i * CELL_M, south_m + j * CELL_M) for i, j in corners]
    roof_ring = lidar.simplify_ring(metres, lidar.OUTLINE_TOLERANCE_M)
    if len(roof_ring) < 3 or ring_problem(roof_ring) is not None:
        roof_ring = metres
    cells_outline_m2 = ring_area(roof_ring) if len(roof_ring) >= 3 else None
    drawn_as = "grid"
    if outline == "alpha":
        alpha = lidar.alpha_ring(east[on], north[on], plan_m2)
        if alpha:
            roof_ring, drawn_as = alpha, "alpha"
    elif outline == "fitted":
        fitted = lidar.fitted_ring(mask, east[on], north[on], west_m=west_m, south_m=south_m)
        if fitted:
            roof_ring, drawn_as = fitted, "fitted"
    elif outline == "squared":
        squared = lidar.squared_ring(mask, east[on], north[on], west_m=west_m, south_m=south_m)
        if squared:
            roof_ring, drawn_as = squared, "squared"
    if reaches_edge:
        refusals.append(
            (
                "walls",
                E.GEO_LIDAR_FOOTPRINT_UNCERTAIN,
                "the building comes within 1 m of the edge of the area read: it may be cut "
                "there or be a block of attached roofs",
            )
        )

    # Step 3: the walls (none from a roof the area read may cut or that runs into others).
    walls: list[tuple[float, float]] | None = None
    method: Literal["mitre", "raster"] | None = None
    if not reaches_edge:
        walls = offset_inward_mitre(roof_ring, overhang_m)
        method = "mitre"
        if walls is None:
            walls = offset_inward_raster(roof_ring, overhang_m)
            method = "raster"
    if walls is None and not reaches_edge:
        method = None
        refusals.append(
            (
                "walls",
                E.GEO_SHELL_WALLS_UNREAD,
                f"the roof outline does not survive moving it {overhang_m:.2f} m inward",
            )
        )

    # Step 5: the planes.
    pts = np.column_stack([east[on], north[on], bz])
    planes, plane_of = _planes_on(pts, plane_seed, wall_planes, wall_angle_deg)
    if seen is not None:
        seen.plane = np.full(len(east), -1, dtype=np.int64)
        seen.plane[on] = plane_of
    plane_list: list[Plane] = []
    roof_area: float | None = None
    pitch: float | None = None
    if planes:
        cell_plane = _cell_planes(mask, ci[on], cj[on], plane_of, len(planes))
        slopes = [plane_slope_deg(nrm) for nrm, _ in planes]
        cells = [int((cell_plane == q).sum()) for q in range(len(planes))]
        cell_area = CELL_M * CELL_M
        roof_area = sum(
            c * cell_area / math.cos(math.radians(s)) for c, s in zip(cells, slopes, strict=True)
        )
        covered = sum(cells)
        pitch = (
            sum(c * s for c, s in zip(cells, slopes, strict=True)) / covered if covered else None
        )
        for q, ((normal, _), s, c) in enumerate(zip(planes, slopes, cells, strict=True)):
            plane_list.append(
                Plane(
                    (float(normal[0]), float(normal[1]), float(normal[2])),
                    s,
                    int((plane_of == q).sum()),
                    c * cell_area,
                )
            )
    else:
        refusals.append(
            ("roof", E.GEO_SHELL_NO_PLANES, "no roof plane of at least 12 points was found")
        )

    # Step 6: eaves and rakes, and each eave's height.
    edges: list[Edge] = []
    gutter: float | None = None
    eave_main: float | None = None
    if planes:
        edges = _classify_edges(roof_ring, pts, plane_of, planes, ground)
        gutter = sum(ed.length_m for ed in edges if ed.kind == "eave")
        eave_main = main_eave(edges)

    # Trees over the roof: the share of roof cells with a first-of-many return above the roof.
    canopy: float | None = None
    if bool((nr > 0).any()):
        over = (rn == 1) & (nr > 1) & mask[ci, cj] & (z - ground > eave + 0.5)
        if planes:
            cp = _cell_planes(mask, ci[on], cj[on], plane_of, len(planes))
            q = cp[ci, cj]
            has = over & (q >= 0)
            if has.any():
                pn = np.array([planes[int(v)][0] for v in q[has]])
                po = np.array([planes[int(v)][1] for v in q[has]])
                p3 = np.column_stack([east[has], north[has], z[has]])
                above = (p3 * pn).sum(axis=1) - po > 0.5
                keep = np.zeros(len(z), dtype=bool)
                keep[np.nonzero(has)[0][above]] = True
                over = keep
        cov = np.zeros_like(mask)
        cov[ci[over], cj[over]] = True
        canopy = float((cov & mask).sum()) / float(mask.sum())
        if canopy > MAX_CANOPY_SHARE:
            return Shell(
                E.GEO_SHELL_UNDER_TREES,
                chosen,
                (
                    (
                        "building",
                        E.GEO_SHELL_UNDER_TREES,
                        f"trees stand over {canopy:.0%} of the roof: its points cannot be told "
                        "from the trees'",
                    ),
                ),
                roof_outline_m=tuple(roof_ring),
                roof_plan_m2=plan_m2,
                canopy_share=canopy,
                building_points=int(on.sum()),
                distance_m=distance,
                outline_method=drawn_as,
                datum_shift_m=placed,
                cells_outline_m2=cells_outline_m2,
            )

    perimeter = ring_perimeter(walls) if walls is not None else None

    def to_lonlat(point: tuple[float, float]) -> tuple[float, float]:
        return from_mercator(cx + point[0] / k, cy + point[1] / k)

    lonlat = tuple(to_lonlat(p) for p in walls) if walls is not None else ()
    wall_h = eave_main if eave_main is not None else eave
    first = refusals[0][1] if refusals else None
    return Shell(
        code=first,
        classification=chosen,
        refusals=tuple(refusals),
        roof_outline_m=tuple(roof_ring),
        roof_plan_m2=plan_m2,
        roof_perimeter_m=ring_perimeter(roof_ring),
        overhang_m=overhang_m,
        wall_outline_m=tuple(walls) if walls is not None else (),
        wall_outline_lonlat=lonlat,
        roof_outline_lonlat=tuple(to_lonlat(p) for p in roof_ring),
        edges_lonlat=tuple((to_lonlat(e.start), to_lonlat(e.end)) for e in edges),
        footprint_m2=ring_area(walls) if walls is not None else None,
        perimeter_m=perimeter,
        long_side_m=long_side(walls) if walls is not None else None,
        offset_method=method,
        ground_elevation_m=ground,
        eave_m=eave,
        eave_main_m=eave_main,
        ridge_m=ridge,
        stories_estimate=_stories(eave_main if eave_main is not None else eave),
        planes=tuple(plane_list),
        roof_area_m2=roof_area,
        pitch_deg=pitch,
        edges=tuple(edges),
        gutter_m=gutter,
        wall_face_m2=perimeter * wall_h if perimeter is not None else None,
        building_points=int(on.sum()),
        grown_points=grown,
        canopy_share=canopy,
        reaches_box_edge=reaches_edge,
        distance_m=distance,
        outline_method=drawn_as,
        datum_shift_m=placed,
        kept_to_footprint=kept is not None,
        footprint_moved_m=moved,
        cells_outline_m2=cells_outline_m2,
    )


def _stories(eave_m: float) -> int:
    return 1 if eave_m < STOREY_EAVE_M[0] else 2 if eave_m < STOREY_EAVE_M[1] else 3


def stories_at(eave_m: float) -> int:
    """The storeys a wall height reads as (:data:`STOREY_EAVE_M`): the shell's own
    ``stories_estimate``, for a caller that holds the height (the draft step's check against
    the appraisal's storeys, EVAL_REPORT 207)."""
    return _stories(eave_m)


def _weighted_median(pairs: Sequence[tuple[float, float]]) -> float:
    """The value at which half the total weight lies below (pairs are (value, weight))."""
    ordered = sorted(pairs)
    total = sum(w for _, w in ordered)
    run = 0.0
    for value, w in ordered:
        run += w
        if run >= total / 2:
            return value
    return ordered[-1][0]


def _cell_planes(
    mask: NDArray[np.bool_],
    ci: NDArray[np.int64],
    cj: NDArray[np.int64],
    plane_of: NDArray[np.int64],
    count: int,
) -> NDArray[np.int64]:
    """Each roof cell's plane: the one most of its points belong to; a cell with no planed
    point takes the nearest planed cell's. Cells off the roof are -1."""
    from scipy import ndimage

    nx, ny = mask.shape
    votes = np.zeros((nx * ny, count), dtype=np.int64)
    has = plane_of >= 0
    np.add.at(votes, (ci[has] * ny + cj[has], plane_of[has]), 1)
    best = votes.argmax(axis=1).reshape(nx, ny)
    planed = (votes.sum(axis=1) > 0).reshape(nx, ny) & mask
    out = np.full((nx, ny), -1, dtype=np.int64)
    if not planed.any():
        return out
    _, (ii, jj) = ndimage.distance_transform_edt(~planed, return_indices=True)
    filled = best[ii, jj]
    out[mask] = filled[mask]
    return out


def _classify_edges(
    ring: Sequence[tuple[float, float]],
    pts: NDArray[np.float64],
    plane_of: NDArray[np.int64],
    planes: Sequence[tuple[NDArray[np.float64], float]],
    ground: float = 0.0,
) -> list[Edge]:
    """Step 6: each outline edge as eave, rake or other, by the planes of the roof points within
    ``EDGE_BAND_M`` inside it (one vote a point). An eave's height is where its planes meet the
    edge: each voting point's plane evaluated at the point's foot on the edge, the median, above
    the ground (the points' own heights would read high by the band's depth times the pitch)."""
    p = np.asarray(ring, dtype=np.float64)
    out: list[Edge] = []
    cos45 = math.cos(math.radians(45.0))
    normals = np.array([n for n, _ in planes]) if planes else np.zeros((0, 3))
    offsets = np.array([o for _, o in planes]) if planes else np.zeros(0)
    for k in range(len(p)):
        a, b = p[k], p[(k + 1) % len(p)]
        d = b - a
        length = float(math.hypot(d[0], d[1]))
        if length == 0:
            continue
        t = d / length
        outward = np.array([t[1], -t[0]])  # right of a counter-clockwise ring's edge
        rel = pts[:, :2] - a
        s = rel @ t
        depth = -(rel @ outward)  # metres inside the edge
        band = (s >= 0) & (s <= length) & (depth >= -0.25) & (depth <= EDGE_BAND_M)
        band &= plane_of >= 0
        idx = np.nonzero(band)[0]
        kind: Literal["eave", "rake", "other", "unknown"] = "unknown"
        height: float | None = None
        if idx.size:
            q = plane_of[idx]
            nrm = normals[q]
            slope = np.degrees(np.arccos(np.clip(np.abs(nrm[:, 2]), 0.0, 1.0)))
            horiz = np.hypot(nrm[:, 0], nrm[:, 1])
            c = np.where(horiz > 0, (nrm[:, :2] @ outward) / np.where(horiz > 0, horiz, 1.0), 0.0)
            vote = np.where(
                slope < FLAT_DEG,
                0,
                np.where(c >= cos45, 0, np.where(np.abs(c) < cos45, 1, 2)),
            )
            counts = np.bincount(vote, minlength=3)
            kinds: tuple[Literal["eave", "rake", "other"], ...] = ("eave", "rake", "other")
            kind = kinds[int(np.argmax(counts))]
            if kind == "eave":
                sel = idx[vote == 0]
                foot = a + np.outer(np.clip(s[sel], 0.0, length), t)
                ns = normals[plane_of[sel]]
                at_edge = (offsets[plane_of[sel]] - (ns[:, :2] * foot).sum(axis=1)) / ns[:, 2]
                height = float(np.median(at_edge)) - ground
        out.append(
            Edge(
                (float(a[0]), float(a[1])),
                (float(b[0]), float(b[1])),
                length,
                kind,
                _facing(float(outward[0]), float(outward[1])),
                height,
            )
        )
    return out


def main_eave(edges: Sequence[Edge]) -> float | None:
    """The main eave height: the eave edges' heights grouped into levels (a gap over
    ``LEVEL_GAP_M`` starts a new level), the highest level holding at least
    ``MAIN_LEVEL_SHARE`` of the eave length, its median by length. A one-storey wing or a
    porch roof lower than the main block forms its own level and is passed over; the wall
    face then uses one eave for the whole building, as a takeoff from elevations does."""
    pairs = sorted((e.height_m, e.length_m) for e in edges if e.kind == "eave" and e.height_m)
    if not pairs:
        return None
    total = sum(w for _, w in pairs)
    levels: list[list[tuple[float, float]]] = [[pairs[0]]]
    for h, w in pairs[1:]:
        if h - levels[-1][-1][0] > LEVEL_GAP_M:
            levels.append([])
        levels[-1].append((h, w))
    for level in reversed(levels):
        if sum(w for _, w in level) >= MAIN_LEVEL_SHARE * total:
            return _weighted_median(level)
    return _weighted_median(pairs)


@dataclass(frozen=True, slots=True)
class WallHeight:
    """The wall height read again (:func:`reread_wall_height`)."""

    heights_m: tuple[float | None, ...]  # each re-read's main eave; None where it found none
    median_m: float | None  # of the re-reads that found one
    agree: int  # re-reads within REREAD_AGREE of the median
    steady: bool


def weigh_rereads(heights: Sequence[float | None]) -> WallHeight:
    """The re-reads' verdict: their median, how many are within :data:`REREAD_AGREE` of it, and
    steady when at least :data:`REREAD_STEADY` of all the re-reads are (a re-read that found no
    eave agrees with nothing)."""
    found = sorted(h for h in heights if h is not None and h > 0)
    if not found:
        return WallHeight(tuple(heights), None, 0, False)
    mid = len(found) // 2
    median = found[mid] if len(found) % 2 else (found[mid - 1] + found[mid]) / 2.0
    agree = sum(1 for h in found if abs(h - median) <= REREAD_AGREE * median)
    return WallHeight(tuple(heights), median, agree, agree >= REREAD_STEADY * len(heights))


def reread_wall_height(
    points: ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    reads: int = REREADS,
    **settings: Any,
) -> WallHeight:
    """The main eave height read ``reads`` more times from the same points (EVAL_REPORT 135).

    One read of the wall height can hang on a handful of points: the planes are found by a
    random sampler, an eave's edge by which plane wins it, and the main level by a share of
    the eave length, so on about one house in ten leaving out 1 % of the points moves the
    height by over 10 % (section 135.1). The remedy is the delete-a-group jackknife (Shao and
    Wu 1989): each re-read leaves out :data:`REREAD_DROP` of the points, drawn with its own
    seed, and fits the planes with its own seed; everything else is :func:`derive` with the
    same ``settings``. The median of the re-reads is the height a draft should use, and the
    re-reads that disagree with it say when no height should be drafted at all
    (:func:`weigh_rereads`). Deterministic: the seeds are fixed. CPU: call on a thread."""
    if reads < 1:
        raise ValueError("at least one re-read")
    return weigh_rereads([reread_one(points, lon, lat, box, k, **settings) for k in range(reads)])


def reread_one(
    points: ShellPoints, lon: float, lat: float, box: Sequence[float], k: int, **settings: Any
) -> float | None:
    """Re-read number ``k`` of :func:`reread_wall_height`: its main eave height, or ``None``.
    Its own call so a caller can report progress between re-reads (a large roof takes a
    while). CPU: call on a thread."""
    keep = np.random.default_rng(REREAD_SEED + k).random(points.x.size) >= REREAD_DROP
    part = ShellPoints(
        points.x[keep],
        points.y[keep],
        points.z[keep],
        points.cls[keep],
        points.return_number[keep],
        points.number_of_returns[keep],
        points.project,
    )
    return derive(part, lon, lat, box, plane_seed=RANSAC_SEED + 1 + k, **settings).eave_main_m


@dataclass(frozen=True, slots=True)
class Kept:
    """What :func:`derive_kept` read: the shell, :func:`derive`'s keywords for it (a re-read
    of the same building passes them), and what was done when the roof was kept to the
    footprint on record (``None`` when it was not)."""

    shell: Shell
    how: dict[str, Any]
    note: dict[str, Any] | None = None
    #: EVAL_REPORT 209: set when the shell is the second read with the looser flatness limit
    #: (the first found no building); ``None`` when the first read stands.
    rough: dict[str, Any] | None = None


def _footprint_ring(footprint: object) -> tuple[tuple[tuple[float, float], ...], float] | None:
    if not isinstance(footprint, Mapping):
        return None
    ring, area = footprint.get("outline"), footprint.get("area_m2")
    if not isinstance(ring, list) or isinstance(area, bool) or not isinstance(area, (int, float)):
        return None
    try:
        corners = tuple((float(c[0]), float(c[1])) for c in ring)
    except (TypeError, ValueError, IndexError):
        return None
    if len(corners) < 3 or not math.isfinite(area) or area <= 0:
        return None
    return corners, float(area)


def _copy_seen(source: Seen, target: Seen) -> None:
    for name in Seen.__slots__:
        setattr(target, name, getattr(source, name))


def derive_kept(
    points: ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    footprint: object,
    *,
    when: KeepWhen = "larger",
    over: float = KEEP_OVER,
    margin_m: float = KEEP_MARGIN_M,
    align: KeepAlign = KEEP_ALIGN,
    by: KeepBy = "outline",
    left: KeepLeftOut = "off",
    rough: RoughRoofs = "off",
    rough_std_m: float = ROUGH_PLANAR_STD_M,
    seen: Seen | None = None,
    **how: Any,
) -> Kept:
    """:func:`derive`, and where the roof it finds is more than this building's, the same read
    again with the points kept to the footprint on record (EVAL_REPORT 154).

    ``footprint`` is the stored footprint (:func:`basis.geo.structures.as_record`: ``outline``
    and ``area_m2``); anything else, or ``when="off"``, is :func:`derive` alone. ``larger``:
    the read is made again when the first roof's outline holds more than ``over`` times the
    footprint's area; ``always``: on every building with a footprint. ``by`` (EVAL_REPORT
    201) says which outline that is: ``outline`` the one drawn, ``grid`` the cells' own
    whichever was drawn, so the same roof is kept or not kept under every outline. The second
    read replaces the first only when it finds a building; ``note`` then says why it was made,
    the two areas and how the footprint was moved (and ``by`` when it is not the outline
    drawn). ``left`` (EVAL_REPORT 202): with ``flag`` the note of a kept read also carries
    ``left_out``, what it left out of the first roof (:func:`left_out`) with ``marked``
    (:func:`left_out_marked`) and the rule it was put to; the shell is the same either way.
    ``seen`` is filled with what the kept read worked on (:class:`Seen`).

    ``rough`` (EVAL_REPORT 209; the default is the read as it was): with ``retry``, a first
    read that finds no building (``GEO_SHELL_NO_BUILDING``) where ``footprint`` holds a
    footprint on record is made once more with the flatness limit at ``rough_std_m``. With
    no footprint on record the refusal stands (nothing would check a tree read as a roof).
    The second read stands only if it finds a building;
    everything after (the footprint keep, a re-read of the wall height through ``how``) then
    works on it, and ``rough`` on the result says so. A first read that found a building is
    never read again for this, so a roof drafted without the setting is drafted the same
    with it."""
    watched = seen is not None or left != "off"
    first_seen = Seen() if watched else None
    first = derive(points, lon, lat, box, seen=first_seen, **how)
    retried: dict[str, Any] | None = None
    limit = float(how.get("planar_std_m", PLANAR_STD_M))
    if (
        rough == "retry"
        and first.code == E.GEO_SHELL_NO_BUILDING
        and first.roof_plan_m2 is None
        and how.get("classification", "auto") != "lidar"
        and rough_std_m > limit
        and _footprint_ring(footprint) is not None
    ):
        rough_how = {**how, "planar_std_m": rough_std_m}
        rough_seen = Seen() if watched else None
        second = derive(points, lon, lat, box, seen=rough_seen, **rough_how)
        if second.roof_plan_m2 is not None:
            first, first_seen, how = second, rough_seen, rough_how
            retried = {
                "method": "basis.geo.shell.derive_kept (EVAL_REPORT 209)",
                "why": "no building found with the usual flatness limit",
                "planar_std_m": rough_std_m,
                "usual_m": limit,
            }

    def keep_first() -> Kept:
        if seen is not None and first_seen is not None:
            _copy_seen(first_seen, seen)
        return Kept(first, dict(how), rough=retried)

    on_record = None if when == "off" else _footprint_ring(footprint)
    if on_record is None:
        return keep_first()
    ring, area = on_record
    roof = ring_area(first.roof_outline_m) if len(first.roof_outline_m) >= 3 else first.roof_plan_m2
    if by == "grid" and first.cells_outline_m2 is not None:
        roof = first.cells_outline_m2
    why: str | None = None
    if when == "always":
        why = "always"
    elif roof is not None and roof > over * area:
        why = "larger"
    if why is None:
        return keep_first()
    kept_how = {**how, "keep_to": ring, "keep_margin_m": margin_m, "keep_align": align}
    again_seen = Seen() if watched else None
    again = derive(points, lon, lat, box, seen=again_seen, **kept_how)
    if again.roof_plan_m2 is None or not again.kept_to_footprint:
        return keep_first()
    if seen is not None and again_seen is not None:
        _copy_seen(again_seen, seen)
    gone: dict[str, Any] = {}
    if left != "off" and first_seen is not None and again_seen is not None:
        measured = left_out(first, first_seen, again, again_seen)
        if measured is not None:
            gone["left_out"] = {
                **measured,
                "marked": left_out_marked(measured),
                "rule": {"method": "EVAL_REPORT 202", **LEFT_OUT_PART},
            }
    return Kept(
        again,
        kept_how,
        {
            "method": "basis.geo.shell.derive_kept (EVAL_REPORT 154)",
            "why": why,
            "roof_before_m2": None if roof is None else round(roof, 1),
            "footprint_m2": round(area, 1),
            "over": over,
            "margin_m": margin_m,
            "align": align,
            "moved_m": [again.footprint_moved_m[0], again.footprint_moved_m[1]],
            # Written only when it is not the outline drawn, so a record made as before is
            # the record it was.
            **({"by": by} if by != "outline" else {}),
            # Written only with GEO_SHELL_KEEP_LEFT_OUT, for the same reason.
            **gone,
        },
        rough=retried,
    )


def left_out(first: Shell, first_seen: Seen, kept: Shell, kept_seen: Seen) -> dict[str, Any] | None:
    """What a read kept to the footprint leaves out of the first read's roof (EVAL_REPORT 202):
    counts and sizes of the roof points the first read gave the building and the kept read did
    not, for a check to weigh. Nothing here is a quantity a row is drafted from.

    ``points_first`` and ``points_lost``; the two reads' roof cells (``plan_first_m2``,
    ``plan_kept_m2``); ``planes``: each roof plane of the first read that lost a point, with
    its slope, the roof cells it covered, its points and how many of them were left out;
    ``on_planes``: the share of the points left out that lay on one of the first read's
    planes (a tree's do not); ``height_lost_m`` and ``height_kept_m``: the medians above the
    kept read's ground; ``long_m`` and ``short_m``: the extent of the points left out along
    and across their own long direction (5th to 95th percentile); ``beside``: the share of
    them within 1 m of a point the kept read kept. ``None`` where either read did not say
    which points were the building's or which plane each lay on."""
    a, b, plane = first_seen.building, kept_seen.building, first_seen.plane
    east, north, z = first_seen.east, first_seen.north, first_seen.z
    if a is None or b is None or plane is None or east is None or north is None or z is None:
        return None
    if a.shape != b.shape:
        return None
    lost = a & ~b
    count = int(lost.sum())
    planes = []
    for q, p in enumerate(first.planes):
        on = plane == q
        gone = int((on & lost).sum())
        if gone:
            planes.append(
                {
                    "slope_deg": round(p.slope_deg, 1),
                    "plan_m2": round(p.plan_m2, 2),
                    "points": int(on.sum()),
                    "points_lost": gone,
                }
            )
    out: dict[str, Any] = {
        "points_first": int(a.sum()),
        "points_lost": count,
        "plan_first_m2": None if first.roof_plan_m2 is None else round(first.roof_plan_m2, 2),
        "plan_kept_m2": None if kept.roof_plan_m2 is None else round(kept.roof_plan_m2, 2),
        "planes": planes,
    }
    if count == 0:
        return out
    out["on_planes"] = round(float((plane[lost] >= 0).mean()), 3)
    ground = kept.ground_elevation_m
    if ground is None:
        ground = first.ground_elevation_m
    stays = a & b
    if ground is not None:
        out["height_lost_m"] = round(float(np.median(z[lost])) - ground, 2)
        if stays.any():
            out["height_kept_m"] = round(float(np.median(z[stays])) - ground, 2)
    xy = np.column_stack([east[lost], north[lost]])
    if count >= 3:
        centred = xy - xy.mean(axis=0)
        _, _, axes = np.linalg.svd(centred, full_matrices=False)
        along, across = centred @ axes[0], centred @ axes[1]
        out["long_m"] = round(float(np.percentile(along, 95) - np.percentile(along, 5)), 2)
        out["short_m"] = round(float(np.percentile(across, 95) - np.percentile(across, 5)), 2)
    if stays.any():
        from scipy.spatial import cKDTree

        near, _ = cKDTree(np.column_stack([east[stays], north[stays]])).query(xy)
        out["beside"] = round(float((near <= LEFT_OUT_BESIDE_M).mean()), 3)
    return out


def left_out_marked(left: Mapping[str, Any] | None) -> bool:
    """Whether what a kept read left out (:func:`left_out`) looks like a part of this building
    the footprint on record does not show, by :data:`LEFT_OUT_PART` (EVAL_REPORT 202): a
    material area of roof cells lost, the points left out lying on roof planes, and no more
    than a part of the first roof. A mark for the engineer; no quantity follows from it."""
    if not isinstance(left, Mapping):
        return False
    first, lost = left.get("points_first"), left.get("points_lost")
    before, after, on = left.get("plan_first_m2"), left.get("plan_kept_m2"), left.get("on_planes")
    if not first or not lost or before is None or after is None or on is None:
        return False
    return (
        float(before) - float(after) >= LEFT_OUT_PART["min_m2"]
        and float(on) >= LEFT_OUT_PART["min_on_planes"]
        and int(lost) / int(first) <= LEFT_OUT_PART["max_share"]
    )


@dataclass(frozen=True, slots=True)
class SideGrade:
    """The ground beside one side of the building (:func:`side_grades`)."""

    side: str  # the side's name as the caller gave it (north, east, south, west)
    azimuth_deg: float  # the side's outward normal
    grade_m: float | None  # the side's ground less the shell's ground; None: too few points
    points: int


def side_grades(
    points: ShellPoints,
    lon: float,
    lat: float,
    s: Shell,
    sides: Sequence[tuple[str, float]],
    *,
    strip_m: tuple[float, float] = SIDE_GRADE_STRIP_M,
    corners: Literal["split", "skip"] = "split",
) -> tuple[SideGrade, ...]:
    """The ground beside each side of the building, against the shell's one ground
    (EVAL_REPORT 153).

    The shell's wall height is its main eave above the median ground 2 to 15 m around the
    building: one number a building. On a sloping lot a wall's own height is its eave above
    the ground at that wall (the building codes' grade plane is taken within 6 ft of the
    walls; a siding take-off is made elevation by elevation), and the downhill wall of a
    hillside house was read 28 % short by the one number. A side's ground is the median of
    the ground-class points outside the roof outline and ``strip_m`` from it that lie out
    from the outline within :data:`SIDE_GRADE_FACING_DEG` of the side's outward normal
    (``sides``: name and azimuth, as :func:`basis.geo.facade.sides` gives them). The
    direction is from the outline's nearest point to the ground point: in front of an edge
    that is the edge's normal, and beyond a corner it is the way the point lies from the
    corner, so a corner's ground is split between its two sides down the middle and no
    point's side hangs on the order of the outline's edges. ``corners="skip"`` leaves the
    ground beyond a corner out instead (scored in section 153; fewer points on an outline
    of many corners). ``None`` where fewer than :data:`SIDE_GRADE_MIN_POINTS` are there
    (paving, water, trees, a party wall). Reads the points only; the shell is not changed.
    CPU: call on a thread."""
    ring = np.asarray(s.roof_outline_m, dtype=np.float64)
    ground = s.ground_elevation_m
    if ring.shape[0] < 3 or ground is None or not sides:
        return tuple(SideGrade(name, float(az) % 360.0, None, 0) for name, az in sides)
    near, far = strip_m
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    # The points' frame: east and north of the pin's spot in it (derive's px, py).
    px, py = cx - s.datum_shift_m[0] / k, cy - s.datum_shift_m[1] / k
    is_ground = points.cls == lidar.GROUND
    east = (points.x[is_ground] - px) * k
    north = (points.y[is_ground] - py) * k
    z = points.z[is_ground]
    box = (
        (east >= ring[:, 0].min() - far)
        & (east <= ring[:, 0].max() + far)
        & (north >= ring[:, 1].min() - far)
        & (north <= ring[:, 1].max() + far)
    )
    east, north, z = east[box], north[box], z[box]
    a, b = ring, np.roll(ring, -1, axis=0)
    ab = b - a
    length2 = np.maximum((ab**2).sum(axis=1), 1e-12)
    picked_z: list[NDArray[np.float64]] = []
    picked_way: list[NDArray[np.float64]] = []
    for start in range(0, east.size, 4096):  # in pieces: a large roof has hundreds of edges
        e, n = east[start : start + 4096], north[start : start + 4096]
        t = ((e[:, None] - a[None, :, 0]) * ab[None, :, 0]) + (
            (n[:, None] - a[None, :, 1]) * ab[None, :, 1]
        )
        t = np.clip(t / length2[None, :], 0.0, 1.0)
        dx = e[:, None] - (a[None, :, 0] + t * ab[None, :, 0])
        dy = n[:, None] - (a[None, :, 1] + t * ab[None, :, 1])
        dist = np.hypot(dx, dy)
        nearest = dist.argmin(axis=1)
        rows = np.arange(e.size)
        d = dist[rows, nearest]
        # Which way the point lies from the outline, as a compass bearing.
        way = np.degrees(np.arctan2(dx[rows, nearest], dy[rows, nearest])) % 360.0
        t_near = t[rows, nearest]
        beside = (
            (t_near > 1e-9) & (t_near < 1.0 - 1e-9)
            if corners == "skip"
            else np.ones(e.size, dtype=bool)
        )
        rise = b[None, :, 1] - a[None, :, 1]
        crosses = ((a[None, :, 1] > n[:, None]) != (b[None, :, 1] > n[:, None])) & (
            e[:, None]
            < ab[None, :, 0] * (n[:, None] - a[None, :, 1]) / np.where(rise == 0, 1e-12, rise)
            + a[None, :, 0]
        )
        outside = crosses.sum(axis=1) % 2 == 0
        keep = outside & beside & (d >= near) & (d <= far)
        picked_z.append(z[start : start + 4096][keep])
        picked_way.append(way[keep])
    zs = np.concatenate(picked_z) if picked_z else np.empty(0)
    ways = np.concatenate(picked_way) if picked_way else np.empty(0)
    out: list[SideGrade] = []
    for name, azimuth in sides:
        mine = np.abs((ways - azimuth + 180.0) % 360.0 - 180.0) <= SIDE_GRADE_FACING_DEG
        count = int(mine.sum())
        grade = float(np.median(zs[mine])) - ground if count >= SIDE_GRADE_MIN_POINTS else None
        out.append(SideGrade(name, float(azimuth) % 360.0, grade, count))
    return tuple(out)


def side_grades_record(
    grades: Sequence[SideGrade],
    *,
    strip_m: tuple[float, float] = SIDE_GRADE_STRIP_M,
    rule: Literal["line", "ramp"] = "line",
) -> dict[str, Any]:
    """The sides' ground as the gather stores it beside the shell (``shell["side_grades"]``).
    ``strip_m`` is the strip the ground was read in; ``rule="ramp"`` marks the record as read
    for the ramp rule (``GEO_SHELL_SIDE_GRADE_RULE``, EVAL_REPORT 200), and whoever turns a
    side's ground into its height reads the mark (:func:`basis.geo.facade.side_grade_rule`).
    The default record is the record as it was."""
    return {
        "method": "basis.geo.shell.side_grades (EVAL_REPORT 153)",
        "strip_m": list(strip_m),
        **({"rule": rule} if rule != "line" else {}),
        "sides": [
            {
                "side": g.side,
                "azimuth_deg": round(g.azimuth_deg, 2),
                "grade_m": None if g.grade_m is None else round(g.grade_m, 3),
                "points": g.points,
            }
            for g in grades
        ],
    }


@dataclass(frozen=True, slots=True)
class UpperRoof:
    """The roof that starts a level above the main eave (:func:`upper_roof`)."""

    share: float  # of the roof returns on a plane, those on such a plane
    height_m: float | None  # where those planes start above the ground, the median by returns
    planes: int  # how many such planes
    returns: int  # the roof returns on a plane, all of them
    marked: bool  # share >= UPPER_ROOF_SHARE


def upper_roof_of(
    z_above_ground: NDArray[np.float64],
    plane_of: NDArray[np.int64],
    planes: Sequence[tuple[NDArray[np.float64], float]],
    eave_main_m: float,
) -> UpperRoof:
    """How much of the roof starts a level above the main eave. The main eave is read from the
    outline's eave edges (:func:`main_eave`), so a taller block whose own eaves are not on the
    outline is not seen by it: a two-storey block inside a wrap-around porch, or one whose
    eaves end on lower wings and whose outline sides are gable ends. Its roof planes are seen:
    a sloped plane (:data:`UPPER_ROOF_SLOPE_DEG` or steeper; a flatter one is the strip along a
    ridge or a hip's flat top) that starts (:data:`UPPER_ROOF_FOOT_PCT` of its returns' heights)
    :data:`LEVEL_GAP_M` or more above the main eave sits on a wall that is taller than the
    wall height drafted. ``share`` is those planes' returns over all the returns on a plane.
    Pure; reads no quantity and changes none."""
    on_a_plane = plane_of >= 0
    total = int(on_a_plane.sum())
    feet: list[tuple[float, float]] = []
    for k, (normal, _) in enumerate(planes):
        mine = plane_of == k
        n = int(mine.sum())
        if n == 0:
            continue
        slope = math.degrees(
            math.acos(min(1.0, abs(float(normal[2])) / float(np.linalg.norm(normal))))
        )
        if slope < UPPER_ROOF_SLOPE_DEG:
            continue
        foot = float(np.percentile(z_above_ground[mine], UPPER_ROOF_FOOT_PCT))
        if foot - eave_main_m >= LEVEL_GAP_M:
            feet.append((foot, float(n)))
    upper = int(sum(w for _, w in feet))
    share = upper / total if total else 0.0
    return UpperRoof(
        share=share,
        height_m=_weighted_median(feet) if feet else None,
        planes=len(feet),
        returns=total,
        marked=share >= UPPER_ROOF_SHARE,
    )


def upper_roof(s: Shell, seen: Seen, how: Mapping[str, Any]) -> UpperRoof | None:
    """:func:`upper_roof_of` for a derived shell, from what :func:`derive` saw (``seen`` as it
    filled it; ``how`` the keywords it was called with, so the planes are the shell's own:
    the same points, seed and wall-plane rule). ``None``: no main eave to compare with."""
    if s.eave_main_m is None or s.ground_elevation_m is None or seen.building is None:
        return None
    if seen.east is None or seen.north is None or seen.z is None:
        return None
    on = seen.building
    pts = np.column_stack([seen.east[on], seen.north[on], seen.z[on]])
    planes, plane_of = _planes_on(
        pts,
        int(how.get("plane_seed", RANSAC_SEED)),
        how.get("wall_planes", "keep"),
        float(how.get("wall_angle_deg", WALL_ANGLE_DEG)),
    )
    if not planes:
        return None
    return upper_roof_of(pts[:, 2] - s.ground_elevation_m, plane_of, planes, s.eave_main_m)


def upper_roof_record(u: UpperRoof) -> dict[str, Any]:
    """The upper roof as the gather stores it beside the shell (``shell["upper_roof"]``)."""
    return {
        "method": "basis.geo.shell.upper_roof (EVAL_REPORT 206)",
        "share": round(u.share, 4),
        "height_m": None if u.height_m is None else round(u.height_m, 3),
        "planes": u.planes,
        "returns": u.returns,
        "marked": u.marked,
    }


def wall_height_record(w: WallHeight) -> dict[str, Any]:
    """The re-reads as the gather stores them beside the shell (``shell["wall_height"]``)."""
    return {
        "method": "basis.geo.shell.reread_wall_height (EVAL_REPORT 135)",
        "reads": len(w.heights_m),
        "heights_m": list(w.heights_m),
        "median_m": w.median_m,
        "agree": w.agree,
        "steady": w.steady,
    }


def as_record(s: Shell) -> dict[str, Any]:
    """The shell as the gather stores it beside the lidar summary (JSON; metres, square metres,
    degrees; the wall outline in lon/lat). A draft for the engineer, never a priced quantity."""
    return {
        "method": "basis.geo.shell (EVAL_REPORT 105)",
        "code": s.code,
        "classification": s.classification,
        "refusals": [{"part": p, "code": c, "reason": r} for p, c, r in s.refusals],
        "overhang_m": s.overhang_m,
        "roof_plan_m2": s.roof_plan_m2,
        "roof_perimeter_m": s.roof_perimeter_m,
        "footprint_m2": s.footprint_m2,
        "perimeter_m": s.perimeter_m,
        "long_side_m": s.long_side_m,
        "wall_outline": [[lon, lat] for lon, lat in s.wall_outline_lonlat],
        "roof_outline": [[lon, lat] for lon, lat in s.roof_outline_lonlat],
        "offset_method": s.offset_method,
        "ground_elevation_m": s.ground_elevation_m,
        "eave_m": s.eave_m,
        "eave_main_m": s.eave_main_m,
        "ridge_m": s.ridge_m,
        "stories_estimate": s.stories_estimate,
        "roof_area_m2": s.roof_area_m2,
        "pitch_deg": s.pitch_deg,
        "planes": [
            {"slope_deg": p.slope_deg, "plan_m2": p.plan_m2, "points": p.points} for p in s.planes
        ],
        "edges": [
            {
                "kind": e.kind,
                "facing": e.facing,
                "length_m": e.length_m,
                "height_m": e.height_m,
                **(
                    {"start": list(s.edges_lonlat[i][0]), "end": list(s.edges_lonlat[i][1])}
                    if i < len(s.edges_lonlat)
                    else {}
                ),
            }
            for i, e in enumerate(s.edges)
        ],
        "gutter_m": s.gutter_m,
        "wall_face_m2": s.wall_face_m2,
        "building_points": s.building_points,
        "grown_points": s.grown_points,
        "canopy_share": s.canopy_share,
        "reaches_box_edge": s.reaches_box_edge,
        "distance_m": s.distance_m,
    }


__all__ = [
    "OVERHANG_PRIOR_M",
    "as_record",
    "main_eave",
    "split_necks",
    "points_in_ring",
    "Edge",
    "Plane",
    "PointsRead",
    "Shell",
    "ShellPoints",
    "WallHeight",
    "reread_one",
    "reread_wall_height",
    "side_grades",
    "side_grades_record",
    "SideGrade",
    "SIDE_GRADE_RAMP_STRIP_M",
    "SIDE_GRADE_STRIP_M",
    "wall_height_record",
    "weigh_rereads",
    "decode_laz_returns",
    "derive_kept",
    "left_out",
    "left_out_marked",
    "LEFT_OUT_PART",
    "KeepLeftOut",
    "UpperRoof",
    "UpperRoofMode",
    "upper_roof",
    "upper_roof_of",
    "stories_at",
    "upper_roof_record",
    "footprint_cells",
    "align_cells",
    "shift_cells",
    "Kept",
    "RoughRoofs",
    "ROUGH_PLANAR_STD_M",
    "KEEP_MARGIN_M",
    "KEEP_OVER",
    "derive",
    "fit_planes",
    "local_normals",
    "long_side",
    "offset_inward_mitre",
    "offset_inward_raster",
    "own_roof_points",
    "read_points",
    "ring_area",
    "ring_perimeter",
]
