"""A house's outside read from Google Earth's 3D surface where there is no lidar (EVAL_REPORT 176).

The viewer prints, at the right of its status bar, the height of the surface under the pointer
("39°05'37.72"N 94°25'21.47"W 316 m"): the photogrammetric 3D mesh where the viewer has one
(the roof, the tree), not the terrain under it. Section 176 found that the measure tool's
"Elevation profile" reads the terrain, not the mesh, on 29 of 30 houses (the roof reads flat),
so a profile across the roof cannot give its eave or ridge; the pointer's readout does. The
capture hovers the pointer over a grid around the pin in a straight-down view and keeps what
the status bar read at each point (``basis.capture``, ``CAPTURE_EARTH_SURFACE``): a coarse
surface model, whole metres, of the house and the ground round it.

:func:`derive` reads that grid the way the lidar shell reads its points (EVAL_REPORT 105), with
the model-driven roof of the building-reconstruction literature (a gable or hip primitive fitted
to the heights inside the outline: Maas and Vosselman 1999; the primitive library of Huang,
Brenner and Sester 2013), because a 1 m reading cannot carry plane segmentation:

1. the ground, a plane (``ground="plane"``, the default; section 176.5): the lower envelope of
   the grid (a plane fitted to the readings, then again to those not above it, until it rests
   on the lowest), then refitted on a ring 1 to 2.5 m outside the building, so a house on a
   sloping lot stands on its own slope. ``ground="level"`` (the first version) takes one
   height, the 10th percentile of the grid, then the median of the ring;
2. the building: the cells at least :data:`RAISED_M` above the ground, the 4-connected part
   under the pin (or the nearest within :data:`SEED_REACH_M`), holes filled; it may not touch
   the edge of the grid (cut, or joined to the neighbour's roof or a tree);
3. the roof outline: that part traced on its cells and squared to the building's direction
   (:func:`_outline`), then brought from the camera's target plane to the eave's (a point h
   above the plane is seen ``(range - h) / range`` as far from the centre);
4. the roof: on the outline's minimum-area rectangle, a flat, a gable (``a + b x`` the distance
   from the long sides) and a hip (``a + b x`` the distance from the nearest side) fitted by
   least squares to the cells inside the outline; the lowest Bayesian information criterion
   wins. ``a`` is the eave's height above the ground, ``atan(b)`` the pitch. A fit whose
   residual is over :data:`MAX_FIT_RMS_M` is not a simple roof and is refused.

Nothing here estimates what was not read: a grid the status bar could not be read on, a pin on
no raised surface, a building cut by the grid's edge or a roof no primitive fits drafts
nothing, with the reason and its code (``E.AERIAL_*``). Pure: numpy and scipy, no I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal

import numpy as np
from numpy.typing import NDArray

from basis.errors.codes import E
from basis.geo import outline as ol

METHOD: Final = "basis.geo.earth_surface (EVAL_REPORT 176)"
VERSION: Final = 1
EARTH_RADIUS_M: Final = 6_371_008.8
#: A grid with fewer of its points read than this share is not used (the status bar was not
#: readable, or the pointer was not over the map).
MIN_READ_SHARE: Final = 0.9
#: Height above the ground at which a cell counts as raised (a building or a tree): half a
#: one-storey eave (2.5 to 3 m on the 30 houses' lidar), so the outline sits near the eave.
RAISED_M: Final = 2.0
#: How far from the pin the nearest raised cell may be when the pin's own cell is not raised.
SEED_REACH_M: Final = 3.0
#: The ground ring outside the building, in metres from its edge.
RING_M: Final = (1.0, 2.5)
MIN_RING_CELLS: Final = 8
#: The smallest building drafted (a house, not a shed or a car).
MIN_PLAN_M2: Final = 40.0
#: A primitive that leaves more than this root-mean-square residual is not this roof's shape
#: (a whole-metre reading alone leaves about 0.29 m).
MAX_FIT_RMS_M: Final = 0.9
#: Plausible eaves and pitches: outside them the fit is not a house's roof.
EAVE_M: Final = (2.0, 15.0)
MAX_PITCH_DEG: Final = 55.0
#: The walls stand this far inside the roof's edge (the lidar drafts' 18 in overhang).
OVERHANG_M: Final = 0.4572
#: The squared outline's shortest edge (two and a half grid steps): a jog under it is a cell's
#: notch, not the wall's (section 176.4: 1.5, 2.5 and 4 m read within 0.1 % of each other on the
#: synthetic roofs; the shortest keeps a real bump-out).
MIN_EDGE_M: Final = 1.5
#: An outline edge within this angle of the ridge is an eave of a gable roof.
EAVE_ALONG_DEG: Final = 30.0
#: The building's cells are opened with a square this many cells each way from its centre
#: (1: 3 x 3, 1.8 m), taking off strips narrower than that (section 176.5).
OPEN_CELLS: Final = 1
#: The most wings a compound roof is cut into (an L is two, a T two or three).
MAX_PIECES: Final = 3
#: A wing's cells further than this (or 2.5 times its residual) off its first fit are the other
#: wing's roof running into it, and are left out of its second fit.
TRIM_M: Final = 0.75
#: A part of the outline smaller than this is a porch or a bay, not a wing with its own roof
#: (section 176.5: il0491's 15 m2 corner was split off as a flat wing, and its gutters lost
#: 11 m); the cut that would make one is not tried.
MIN_WING_M2: Final = 25.0
TRIMS: Final = 3
#: The rings of the building's edge cells left out of the roof's fit: one (the cells on the
#: outline straddle the roof's edge and the ground). EVAL_REPORT 179 measured two, against the
#: mesh's rounded edge (section 176.6, h013).
RIM_CELLS: Final = 1
#: With ``eave_from="edge"`` (EVAL_REPORT 179): the outermost raised cells whose fitted height is
#: within this of the fitted eave are the ones the eave is read on.
EDGE_NEAR_M: Final = 0.5

#: The fewest neighbours a cell's roughness is read on (:func:`roughness`), of the 25 of its
#: 5 x 5 square: a plane through fewer is not a surface's.
ROUGH_MIN_CELLS: Final = 9

RoofKind = Literal["flat", "gable", "hip", "compound"]
OutlineHow = Literal["regular", "cells", "squared"]
GroundHow = Literal["plane", "level"]
#: Where the eave's height comes from: the fitted primitive (the default) or the outermost ring
#: of raised cells (:func:`_edge_eave`, EVAL_REPORT 179).
EaveFrom = Literal["fit", "edge"]
#: Where rough cells are left out (EVAL_REPORT 185): of the roof's fit, or of the building.
RoughUse = Literal["fit", "mask"]
#: The lower envelope's tolerance: a reading this far above the plane still rests on it (the
#: readings are whole metres), and the share of the grid it may not shrink under.
ENVELOPE_M: Final = 0.5
ENVELOPE_MIN_SHARE: Final = 0.15
#: A ground plane steeper than this is not a lot a house stands on (1 in 3).
MAX_GROUND_SLOPE: Final = 1 / 3
Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Grid:
    """The stored readings as arrays: ``z[i, j]`` the surface height (metres above sea level,
    NaN unread) at ``(i * step, j * step)`` metres east and north of the camera's target on
    its plane (``i`` east, ``j`` north; :func:`basis.geo.lidar.trace_outline`'s order)."""

    lat: float
    lon: float
    target_alt_m: float
    range_m: float
    step_m: float
    i0: int
    j0: int
    z: NDArray[np.float64]
    pin_m: Point  # the pin, metres east and north of the target

    def xy(self, i: NDArray[np.int64], j: NDArray[np.int64]) -> NDArray[np.float64]:
        return np.stack([(i + self.i0) * self.step_m, (j + self.j0) * self.step_m], axis=-1)


class GridError(ValueError):
    """A stored record that is not a readable grid."""


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def grid_of(record: Mapping[str, Any], pin: tuple[float, float] | None = None) -> Grid:
    """The grid a capture stored (``readings``: ``[i, j, metres or null]``). ``pin``: (lat,
    lon) of the pin, default the target."""
    lat, lon = _num(record.get("lat")), _num(record.get("lon"))
    alt, rng, step = (
        _num(record.get("target_alt_m")),
        _num(record.get("range_m")),
        _num(record.get("step_m")),
    )
    readings = record.get("readings")
    if None in (lat, lon, alt, rng, step) or not isinstance(readings, list) or not readings:
        raise GridError("the record has no camera or no readings")
    assert lat is not None and lon is not None and alt is not None and rng is not None
    assert step is not None
    if rng <= 0 or step <= 0:
        raise GridError("the range and the step must be positive")
    cells: list[tuple[int, int, float]] = []
    for item in readings:
        if (
            not isinstance(item, list | tuple)
            or len(item) != 3
            or not all(isinstance(k, int) and not isinstance(k, bool) for k in item[:2])
        ):
            raise GridError("a reading is not [i, j, metres]")
        value = _num(item[2]) if item[2] is not None else None
        cells.append((int(item[0]), int(item[1]), math.nan if value is None else value))
    ii = np.array([c[0] for c in cells])
    jj = np.array([c[1] for c in cells])
    i0, j0 = int(ii.min()), int(jj.min())
    z = np.full((int(ii.max()) - i0 + 1, int(jj.max()) - j0 + 1), np.nan)
    z[ii - i0, jj - j0] = [c[2] for c in cells]
    pin_m = (0.0, 0.0) if pin is None else offset_m(lat, lon, pin[0], pin[1])
    return Grid(lat, lon, alt, rng, step, i0, j0, z, pin_m)


def offset_m(lat: float, lon: float, to_lat: float, to_lon: float) -> Point:
    """Metres east and north from (lat, lon) to (to_lat, to_lon) (flat, as the views are)."""
    north = math.radians(to_lat - lat) * EARTH_RADIUS_M
    east = math.radians(to_lon - lon) * EARTH_RADIUS_M * math.cos(math.radians(lat))
    return east, north


def lonlat(lat: float, lon: float, east: float, north: float) -> list[float]:
    """[lon, lat] of the point ``east``, ``north`` metres from (lat, lon)."""
    dlat = math.degrees(north / EARTH_RADIUS_M)
    dlon = math.degrees(east / (EARTH_RADIUS_M * math.cos(math.radians(lat))))
    return [lon + dlon, lat + dlat]


@dataclass(frozen=True, slots=True)
class RoofFit:
    kind: RoofKind
    eave_m: float  # above the ground, at the outline
    slope: float  # rise over run (0 for flat)
    rms_m: float
    cells: int
    rms_by_kind: dict[str, float]
    # A gable whose ridge runs across the rectangle (along its short sides): a wing's roof
    # carried on through the main block of a T or a cross-gable (section 176.5, h010).
    across: bool = False

    @property
    def pitch_deg(self) -> float:
        return math.degrees(math.atan(self.slope))

    def ridge(self, rectangle: Sequence[Point]) -> tuple[NDArray[np.float64], float]:
        """The ridge's direction (a unit vector) on ``rectangle`` and the span the roof falls
        over from it (the rectangle's side across the ridge)."""
        r = np.asarray(rectangle, dtype=np.float64)
        e1, e2 = r[1] - r[0], r[3] - r[0]
        l1, l2 = float(np.hypot(*e1)), float(np.hypot(*e2))
        (long_v, long_m), (short_v, short_m) = sorted(
            ((e1 / l1, l1), (e2 / l2, l2)), key=lambda t: -t[1]
        )
        return (short_v, long_m) if self.across else (long_v, short_m)


@dataclass(frozen=True, slots=True)
class EarthShell:
    """What :func:`derive` read, in metres and square metres; the outlines in lon/lat. A part
    it could not read is None, with ``refusals`` saying which and why."""

    code: str | None
    refusals: tuple[tuple[str, str, str], ...] = ()
    ground_m: float | None = None  # above sea level, the viewer's datum
    raised_cells: int = 0
    roof_outline: list[list[float]] = field(default_factory=list)
    wall_outline: list[list[float]] = field(default_factory=list)
    roof_plan_m2: float | None = None
    perimeter_m: float | None = None  # the walls'
    eave_m: float | None = None
    ridge_m: float | None = None
    pitch_deg: float | None = None
    roof_kind: RoofKind | None = None
    roof_area_m2: float | None = None
    eaves: list[list[list[float]]] = field(default_factory=list)  # [[start, end], ...] lon/lat
    gutter_m: float | None = None
    fit: dict[str, Any] | None = None
    read_share: float | None = None
    ground_slope_pct: float | None = None  # the ground plane's fall, rise over run in %
    # The ground: height = a + b * east + c * north, metres from the grid's target (the
    # plane the raised cells and the roof heights are measured from; pictures draw on it).
    ground_plane: tuple[float, float, float] | None = None
    # Where the building was kept to the footprint on record (:func:`_keep_to_footprint`).
    kept_to_footprint: dict[str, Any] | None = None
    # With ``AERIAL_CUT``: the grid's sides the building reached (west, east, south, north).
    cut_sides: tuple[str, ...] = ()

    def record(self) -> dict[str, Any]:
        """JSON-ready (what a draft writes on its record and the harness keeps)."""
        return {
            "method": METHOD,
            "version": VERSION,
            "code": self.code,
            "refusals": [{"part": p, "code": c, "reason": r} for p, c, r in self.refusals],
            "ground_m": self.ground_m,
            "raised_cells": self.raised_cells,
            "roof_outline": self.roof_outline,
            "wall_outline": self.wall_outline,
            "roof_plan_m2": self.roof_plan_m2,
            "perimeter_m": self.perimeter_m,
            "eave_m": self.eave_m,
            "ridge_m": self.ridge_m,
            "pitch_deg": self.pitch_deg,
            "roof_kind": self.roof_kind,
            "roof_area_m2": self.roof_area_m2,
            "eaves": self.eaves,
            "gutter_m": self.gutter_m,
            "fit": self.fit,
            "read_share": self.read_share,
            "ground_slope_pct": self.ground_slope_pct,
            "ground_plane": None if self.ground_plane is None else list(self.ground_plane),
            "kept_to_footprint": self.kept_to_footprint,
        }


def _refused(code: str, part: str, reason: str, **extra: Any) -> EarthShell:
    return EarthShell(code=code, refusals=((part, code, reason),), **extra)


def _component(raised: NDArray[np.bool_], seed: tuple[int, int]) -> NDArray[np.bool_]:
    from scipy import ndimage

    labels, _count = ndimage.label(raised)  # 4-connected (the default cross)
    part = labels == labels[seed]
    return np.asarray(ndimage.binary_fill_holes(part), dtype=bool)


def _seed(grid: Grid, raised: NDArray[np.bool_]) -> tuple[int, int] | None:
    """The raised cell under the pin, else the nearest raised cell within reach."""
    ii, jj = np.nonzero(raised)
    if len(ii) == 0:
        return None
    xy = grid.xy(ii, jj)
    d = np.hypot(xy[:, 0] - grid.pin_m[0], xy[:, 1] - grid.pin_m[1])
    k = int(np.argmin(d))
    if d[k] > SEED_REACH_M + grid.step_m / 2:
        return None
    return int(ii[k]), int(jj[k])


Plane = tuple[float, float, float]  # z = a + b * east + c * north


def _plane_fit(xy: NDArray[np.float64], z: NDArray[np.float64]) -> Plane:
    a = np.column_stack([np.ones(len(z)), xy[:, 0], xy[:, 1]])
    coef, *_ = np.linalg.lstsq(a, z, rcond=None)
    return float(coef[0]), float(coef[1]), float(coef[2])


def _plane_at(plane: Plane, xy: NDArray[np.float64]) -> NDArray[np.float64]:
    return np.asarray(plane[0] + plane[1] * xy[:, 0] + plane[2] * xy[:, 1], dtype=np.float64)


def _lower_envelope(xy: NDArray[np.float64], z: NDArray[np.float64]) -> Plane:
    """The plane the grid's lowest readings rest on: fitted to every reading, then again to
    those not above it (within :data:`ENVELOPE_M`), until the set stops changing or would
    fall under :data:`ENVELOPE_MIN_SHARE` of the grid; a roof or a tree is above it after the
    first fit and never comes back. The progressive filters of the terrain-model literature
    (Zhang et al. 2003; Axelsson 2000) do this with windows; one plane suffices on 30 m."""
    keep = np.ones(len(z), dtype=bool)
    plane = _plane_fit(xy, z)
    for _ in range(30):
        below = z - _plane_at(plane, xy) <= ENVELOPE_M
        if below.sum() < max(3, ENVELOPE_MIN_SHARE * len(z)) or bool(np.all(below == keep)):
            break
        keep = below
        plane = _plane_fit(xy[keep], z[keep])
    return plane


Rect = list[Point]  # four corners, counter-clockwise


def _bic(fits: Sequence[RoofFit]) -> float:
    """The Bayesian information criterion of fits over disjoint cells taken together."""
    n = sum(f.cells for f in fits)
    rss = sum(f.rms_m**2 * f.cells for f in fits)
    params = sum(1 if f.kind == "flat" else 2 for f in fits)
    return n * math.log(max(rss / max(n, 1), 1e-6)) + params * math.log(max(n, 2))


def _snapped(xs: Sequence[float], snap_m: float) -> list[float]:
    """Cut positions closer than ``snap_m`` taken as one (EVAL_REPORT 185): a group starts at
    a position and takes the ones after it within ``snap_m`` of its start (no chain grows past
    that); the group at either end of the outline stands at that end, any other at its mean.
    A footprint's jog narrower than a wing could be (the outline's corners half a metre apart
    where two walls nearly line up) is generalised away before the cut, as the decomposition
    literature generalises a footprint first (Kada and McKinley 2009; Kada 2007)."""
    groups: list[list[float]] = []
    for x in xs:
        if groups and x - groups[-1][0] < snap_m:
            groups[-1].append(x)
        else:
            groups.append([x])
    out: list[float] = []
    for k, g in enumerate(groups):
        if k == 0:
            out.append(g[0])
        elif k == len(groups) - 1:
            out.append(g[-1])
        else:
            out.append(sum(g) / len(g))
    return out


def _slabs(ring: Sequence[Point], theta: float, axis: int, snap_m: float = 0.0) -> list[Rect]:
    """A rectilinear ring (edges along ``theta`` and ``theta + 90`` degrees) cut into
    rectangles by lines through its corners across ``axis`` (0: cuts at each corner's x in
    the building's frame; 1: at each y), neighbouring slabs of the same span merged: an L or a
    T comes apart into its wings (the cell decomposition of Kada and McKinley 2009). Empty
    when a slab crosses the ring more than once (a U, a courtyard). ``snap_m`` (EVAL_REPORT
    185; 0, the method of section 176, cuts at every corner): cut positions closer than that
    are one cut (:func:`_snapped`)."""
    q = np.asarray(ring, dtype=np.float64)
    c, s_ = math.cos(-theta), math.sin(-theta)
    rot = np.array([[c, -s_], [s_, c]])
    p = q @ rot.T
    if axis == 1:
        p = p[:, ::-1]
    xs = sorted({round(float(x), 6) for x in p[:, 0]})
    if snap_m > 0:
        xs = _snapped(xs, snap_m)
    n = len(p)
    spans: list[tuple[float, float, float, float]] = []  # x0, x1, y0, y1
    for x0, x1 in zip(xs, xs[1:], strict=False):
        if x1 - x0 < 1e-6:
            continue
        mid = (x0 + x1) / 2
        ys = sorted(
            float(p[k][1] + (p[(k + 1) % n][1] - p[k][1]) * (mid - p[k][0]) / dx)
            for k in range(n)
            if (dx := float(p[(k + 1) % n][0] - p[k][0])) != 0
            and min(p[k][0], p[(k + 1) % n][0]) < mid < max(p[k][0], p[(k + 1) % n][0])
        )
        if len(ys) != 2:
            return []
        if spans and abs(spans[-1][2] - ys[0]) < 1e-6 and abs(spans[-1][3] - ys[1]) < 1e-6:
            spans[-1] = (spans[-1][0], x1, ys[0], ys[1])
        else:
            spans.append((x0, x1, ys[0], ys[1]))
    back = rot  # rotate by +theta
    out: list[Rect] = []
    for x0, x1, y0, y1 in spans:
        corners = np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
        if axis == 1:
            corners = corners[:, ::-1][[0, 3, 2, 1]]
        world = corners @ back
        out.append([(float(x), float(y)) for x, y in world])
    return out


def _inside(xy: NDArray[np.float64], rect: Rect) -> NDArray[np.bool_]:
    r = np.asarray(rect)
    e1, e2 = r[1] - r[0], r[3] - r[0]
    d = xy - r[0]
    a = d @ e1 / float(e1 @ e1)
    b = d @ e2 / float(e2 @ e2)
    return np.asarray((a >= 0) & (a <= 1) & (b >= 0) & (b <= 1), dtype=bool)


@dataclass(frozen=True, slots=True)
class Piece:
    """One wing of a compound roof: its rectangle and the primitive fitted on it."""

    rect: Rect
    fit: RoofFit

    @property
    def plan_m2(self) -> float:
        r = np.asarray(self.rect)
        return float(np.hypot(*(r[1] - r[0])) * np.hypot(*(r[3] - r[0])))


def fit_compound(
    xy: NDArray[np.float64],
    h: NDArray[np.float64],
    ring: Sequence[Point],
    *,
    snap_m: float = 0.0,
) -> list[Piece] | None:
    """A roof of two to :data:`MAX_PIECES` wings: the squared outline cut into rectangles both
    ways (:func:`_slabs`), a primitive fitted on each wing's cells (:func:`fit_roof`); the cut
    whose wings all fit within :data:`MAX_FIT_RMS_M` with the lowest residual wins. None when
    no cut fits (section 176.5: an L-shaped house no single primitive fits)."""
    if len(ring) < 6:
        return None
    r = np.asarray(ol.min_area_rectangle(np.asarray(ring)))
    e1, e2 = r[1] - r[0], r[3] - r[0]
    along = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
    theta = math.atan2(float(along[1]), float(along[0]))
    best: tuple[float, list[Piece]] | None = None
    for axis in (0, 1):
        rects = _slabs(ring, theta, axis, snap_m)
        if not 2 <= len(rects) <= MAX_PIECES:
            continue
        pieces: list[Piece] = []
        rss = 0.0
        for rect in rects:
            sides = np.asarray(rect)
            a, b = np.hypot(*(sides[1] - sides[0])), np.hypot(*(sides[3] - sides[0]))
            if min(a, b) < 2.0 or a * b < MIN_WING_M2:
                break
            cells = _inside(xy, rect)
            fit = fit_roof(xy[cells], h[cells], rect) if cells.sum() >= 6 else None
            if fit is not None:
                # Where the wings meet, the other wing's roof runs into this one's cells (the
                # valley): leave out what is far off this wing's primitive and fit again.
                wing_xy, wing_h = xy[cells], h[cells]
                for _ in range(TRIMS):
                    off = np.abs(wing_h - roof_height(fit, rect, wing_xy))
                    near = off <= max(TRIM_M, 2.5 * fit.rms_m)
                    if not 6 <= near.sum() < len(near):
                        break
                    refit = fit_roof(wing_xy[near], wing_h[near], rect)
                    if refit is None:
                        break
                    fit = refit
            if fit is None or fit.rms_m > MAX_FIT_RMS_M:
                break
            pieces.append(Piece(rect, fit))
            rss += fit.rms_m**2 * fit.cells
        else:
            cells_total = sum(p.fit.cells for p in pieces)
            score = math.sqrt(rss / max(cells_total, 1))
            if best is None or score < best[0]:
                best = (score, pieces)
    return None if best is None else best[1]


def _keep_to_footprint(
    grid: Grid,
    footprint: object,
    raised: NDArray[np.bool_],
    mask: NDArray[np.bool_],
    margin_m: float | None = None,
    always: bool = False,
) -> tuple[NDArray[np.bool_], dict[str, Any]] | None:
    """The building kept to the footprint on record (the lidar's rule, EVAL_REPORT 154,
    :func:`basis.geo.shell.derive_kept`): where the raised surface under the pin runs to the
    grid's edge or holds more than :data:`basis.geo.shell.KEEP_OVER` times the footprint (a
    tree crown or a neighbour's roof joined to it; section 176.5, mo1223), the footprint is
    moved onto it as the lidar's is (up to 4 m, only where that covers a tenth more of it,
    ``clear``) and only the raised cells within 2 m of it, joined to the pin's, are kept.
    ``(mask, note)``, or None: no footprint, no need, or nothing kept under the pin.
    ``margin_m``: the margin round the moved footprint (default the lidar's,
    :data:`basis.geo.shell.KEEP_MARGIN_M`; EVAL_REPORT 179 measured a narrower one).
    ``always`` (EVAL_REPORT 185): kept to the footprint whenever there is one, not only where
    the raised surface is cut or too large."""
    from scipy import ndimage

    from basis.geo import shell as lidar_shell

    if not isinstance(footprint, list | tuple) or len(footprint) < 3:
        return None
    try:
        ring = np.asarray(
            [offset_m(grid.lat, grid.lon, float(p[1]), float(p[0])) for p in footprint],
            dtype=np.float64,
        )
    except (TypeError, ValueError, IndexError):
        return None
    if not np.all(np.isfinite(ring)):
        return None
    step = grid.step_m
    area = abs(ol.signed_area([(float(x), float(y)) for x, y in ring]))
    if area <= 0:
        return None
    cut = bool(mask[0, :].any() or mask[-1, :].any() or mask[:, 0].any() or mask[:, -1].any())
    before = float(mask.sum()) * step * step
    if not always and not cut and before <= lidar_shell.KEEP_OVER * area:
        return None
    gi, gj = np.meshgrid(np.arange(mask.shape[0]), np.arange(mask.shape[1]), indexing="ij")
    foot = lidar_shell.points_in_ring(grid.xy(gi.ravel(), gj.ravel()), ring).reshape(mask.shape)
    if not foot.any():
        return None
    margin = lidar_shell.KEEP_MARGIN_M if margin_m is None else margin_m
    reach = int(round(lidar_shell.KEEP_ALIGN_M / step))
    di, dj = lidar_shell.align_cells(foot, raised, reach, lidar_shell.KEEP_ALIGN)
    moved = lidar_shell.shift_cells(foot, di, dj)
    near = ndimage.binary_dilation(moved, iterations=max(1, int(round(margin / step))))
    inside = raised & near
    seed = _seed(grid, inside)
    if seed is None:
        return None
    kept = _component(inside, seed)
    return kept, {
        "method": "basis.geo.earth_surface (EVAL_REPORT 176), the rule of EVAL_REPORT 154",
        "source": "the aerial 3D surface",
        "why": "cut" if cut else ("larger" if before > lidar_shell.KEEP_OVER * area else "always"),
        "roof_before_m2": round(before, 1),
        "footprint_m2": round(area, 1),
        "over": lidar_shell.KEEP_OVER,
        "margin_m": margin,
        "align": lidar_shell.KEEP_ALIGN,
        "moved_m": [round(di * step, 2), round(dj * step, 2)],
    }


def _ring(mask: NDArray[np.bool_], step: float) -> NDArray[np.bool_]:
    from scipy import ndimage

    inner = max(1, round(RING_M[0] / step))
    outer = max(inner + 1, round(RING_M[1] / step))
    near = ndimage.binary_dilation(mask, iterations=inner)
    far = ndimage.binary_dilation(mask, iterations=outer)
    return np.asarray(far & ~near, dtype=bool)


def roof_height(
    fit: RoofFit, rectangle: Sequence[Point], xy: NDArray[np.float64]
) -> NDArray[np.float64]:
    """The fitted primitive's height above the ground at ``xy`` (:func:`fit_roof`'s model)."""
    r = np.asarray(rectangle, dtype=np.float64)
    e1, e2 = r[1] - r[0], r[3] - r[0]
    l1, l2 = float(np.hypot(*e1)), float(np.hypot(*e2))
    u, v = (e1 / l1, e2 / l2) if l1 >= l2 else (e2 / l2, e1 / l1)
    long_m, short_m = max(l1, l2), min(l1, l2)
    centre = r.mean(axis=0)
    du = np.clip(long_m / 2 - np.abs((xy - centre) @ u), 0, None)
    dv = np.clip(short_m / 2 - np.abs((xy - centre) @ v), 0, None)
    gable = du if fit.across else dv
    d = {"flat": np.zeros(len(xy)), "gable": gable, "hip": np.minimum(du, dv)}[fit.kind]
    return np.asarray(fit.eave_m + fit.slope * d, dtype=np.float64)


def fit_roof(
    xy: NDArray[np.float64], h: NDArray[np.float64], rectangle: Sequence[Point]
) -> RoofFit | None:
    """The flat, gable and hip primitives on ``rectangle`` (counter-clockwise, four corners)
    fitted to heights ``h`` above the ground at ``xy``; the lowest BIC wins (module doc)."""
    if len(h) < 6 or len(rectangle) != 4:
        return None
    r = np.asarray(rectangle, dtype=np.float64)
    e1, e2 = r[1] - r[0], r[3] - r[0]
    l1, l2 = float(np.hypot(*e1)), float(np.hypot(*e2))
    if l1 <= 0 or l2 <= 0:
        return None
    u, v = (e1 / l1, e2 / l2) if l1 >= l2 else (e2 / l2, e1 / l1)
    long_m, short_m = max(l1, l2), min(l1, l2)
    centre = r.mean(axis=0)
    du = long_m / 2 - np.abs((xy - centre) @ u)
    dv = short_m / 2 - np.abs((xy - centre) @ v)
    n = len(h)
    fits: dict[str, tuple[float, float, float]] = {}
    flat_a = float(np.mean(h))
    fits["flat"] = (flat_a, 0.0, float(np.sum((h - flat_a) ** 2)))
    for kind, d in (
        ("gable", np.clip(dv, 0, None)),
        ("gable_across", np.clip(du, 0, None)),
        ("hip", np.clip(np.minimum(du, dv), 0, None)),
    ):
        design = np.stack([np.ones(n), d], axis=1)
        coef, *_ = np.linalg.lstsq(design, h, rcond=None)
        a, b = float(coef[0]), float(coef[1])
        if b < 0:  # a roof that falls to its middle is no primitive here
            continue
        fits[kind] = (a, b, float(np.sum((h - design @ coef) ** 2)))
    floor = 1e-6

    def bic(kind: str) -> float:
        params = 1 if kind == "flat" else 2
        return n * math.log(max(fits[kind][2] / n, floor)) + params * math.log(n)

    best = min(fits, key=bic)
    a, b, rss = fits[best]
    return RoofFit(
        kind="gable" if best == "gable_across" else best,  # type: ignore[arg-type]
        across=best == "gable_across",
        eave_m=a,
        slope=b,
        rms_m=math.sqrt(rss / n),
        cells=n,
        rms_by_kind={k: round(math.sqrt(v[2] / n), 3) for k, v in fits.items()},
    )


def _ring_length(ring: Sequence[Point]) -> float:
    return sum(math.dist(ring[k], ring[(k + 1) % len(ring)]) for k in range(len(ring)))


def _scaled(ring: Sequence[Point], f: float) -> list[Point]:
    return [(x * f, y * f) for x, y in ring]


def _outline(
    mask: NDArray[np.bool_],
    xy: NDArray[np.float64],
    west: float,
    south: float,
    step: float,
    how: OutlineHow,
) -> list[Point]:
    """The raised cells' outline on the target plane (section 176.4 compared them):

    * ``regular`` (the default): the cells' boundary traced corner by corner and squared to the
      building's direction (its minimum-area rectangle's long side), edges under
      :data:`MIN_EDGE_M` merged (:func:`basis.geo.outline.regularize`); the ``cells`` outline
      where that gives no simple ring;
    * ``cells``: the lidar's own tracer (:func:`basis.geo.outline.trace_cells`, simplified at a
      cell's diagonal), which cuts a corner a single missing cell notches;
    * ``squared``: the squared outline of EVAL_REPORT 172 on the cells' centres, the cells'
      outline where it draws none."""
    if how == "squared":
        ring = ol.squared_outline(mask, xy, west=west, south=south, cell=step)
        if len(ring) >= 3:
            return list(ring)
    if how == "regular":
        raw = list(ol.trace_cells(mask, west=west, south=south, cell=step, tolerance=0.0))
        if len(raw) >= 4:
            r = np.asarray(ol.min_area_rectangle(np.asarray(raw)))
            e1, e2 = r[1] - r[0], r[3] - r[0]
            along = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
            theta = math.atan2(float(along[1]), float(along[0]))
            ring = ol.regularize(raw, theta, min_edge=MIN_EDGE_M)
            if len(ring) >= 3 and list(ring) != ol.ccw(raw):
                return list(ring)
    return list(ol.trace_cells(mask, west=west, south=south, cell=step))


def _compound_roof(
    pieces: Sequence[Piece],
    main: Piece,
    roof_m: Sequence[Point],
    scale: float,
    plan: float,
    grid: Grid,
    refusals: list[tuple[str, str, str]],
) -> tuple[
    RoofKind | None,
    float | None,
    float | None,
    float | None,
    float | None,
    float | None,
    list[list[list[float]]],
    dict[str, Any],
]:
    """The quantities of a roof of wings: the eave the main (largest) wing's, the roof surface
    each wing's plan over its own slope, the ridge the highest wing's, the gutters the outline's
    edges under a wing's eave (a gable wing's along its ridge, a hip wing's all round, a flat
    wing's none). ``scale``: from the wings' plane to the eave's."""
    record: dict[str, Any] = {
        "kind": "compound",
        "pieces": [
            {
                "kind": p.fit.kind,
                "eave_m": round(p.fit.eave_m, 3),
                "slope": round(p.fit.slope, 4),
                "ridge_across": p.fit.across,
                "rms_m": round(p.fit.rms_m, 3),
                "cells": p.fit.cells,
                "plan_m2": round(p.plan_m2 * scale * scale, 2),
                "rect": [lonlat(grid.lat, grid.lon, x * scale, y * scale) for x, y in p.rect],
            }
            for p in pieces
        ],
    }
    for p in pieces:
        if not EAVE_M[0] <= p.fit.eave_m <= EAVE_M[1] or p.fit.pitch_deg > MAX_PITCH_DEG:
            refusals.append(
                (
                    "roof",
                    E.AERIAL_ROOF_UNFIT,
                    f"a wing of the roof is not a house's (eave {p.fit.eave_m:.2f} m, pitch "
                    f"{p.fit.pitch_deg:.1f} degrees)",
                )
            )
            return None, None, None, None, None, None, [], record
    total = sum(p.plan_m2 for p in pieces)
    surface = sum(p.plan_m2 / math.cos(math.radians(p.fit.pitch_deg)) for p in pieces)
    area = plan * surface / total
    pitch = sum(p.plan_m2 * p.fit.pitch_deg for p in pieces) / total

    def ridge_of(p: Piece) -> float:
        span = p.fit.ridge(p.rect)[1] * scale
        return p.fit.eave_m + (p.fit.slope * span / 2 if p.fit.kind != "flat" else 0.0)

    ridge = max(ridge_of(p) for p in pieces)
    rects = [np.asarray(p.rect) * scale for p in pieces]
    eaves: list[list[list[float]]] = []
    gutter = 0.0
    n = len(roof_m)
    for k in range(n):
        a, b = np.asarray(roof_m[k]), np.asarray(roof_m[(k + 1) % n])
        length = float(np.hypot(*(b - a)))
        if length == 0:
            continue
        d = (b - a) / length
        inward = np.array([-d[1], d[0]])  # the ring is counter-clockwise
        steps = max(1, int(length / 0.25))
        under = 0.0
        for t in (np.arange(steps) + 0.5) / steps:
            point = a + (b - a) * t + inward * 0.3
            for piece, rect in zip(pieces, rects, strict=True):
                if not _inside(point[None, :], [tuple(c) for c in rect])[0]:
                    continue
                if piece.fit.kind == "hip":
                    under += length / steps
                elif piece.fit.kind == "gable":
                    cos = abs(float(d @ piece.fit.ridge(piece.rect)[0]))
                    if cos >= math.cos(math.radians(EAVE_ALONG_DEG)):
                        under += length / steps
                break
        if under > 0:
            gutter += under
            eaves.append(
                [
                    lonlat(grid.lat, grid.lon, *map(float, a)),
                    lonlat(grid.lat, grid.lon, *map(float, b)),
                ]
            )
    if gutter == 0:
        refusals.append(("gutter", E.AERIAL_ROOF_UNFIT, "a flat roof: no edge it slopes to"))
    return (
        "compound",
        main.fit.eave_m,
        pitch,
        area,
        ridge,
        gutter or None,
        eaves,
        record,
    )


def _edge_eave(
    mask: NDArray[np.bool_],
    ii: NDArray[np.int64],
    jj: NDArray[np.int64],
    h: NDArray[np.float64],
    seen: NDArray[np.float64],
    pieces: Sequence[tuple[RoofFit, Sequence[Point]]],
) -> float | None:
    """The eave read on the mesh's edge (EVAL_REPORT 179, section 176.10's candidate): the
    median height above the ground of the building's outermost cells that the fitted roof puts
    at its eave (within :data:`EDGE_NEAR_M` of a wing's fitted eave: not a gable's end, which
    rises to the ridge). None when no outer cell is at an eave."""
    from scipy import ndimage

    outer = (mask & ~np.asarray(ndimage.binary_erosion(mask), dtype=bool))[ii, jj] & np.isfinite(h)
    if not outer.any():
        return None
    xy, hh = seen[outer], h[outer]
    near = np.zeros(len(hh), dtype=bool)
    for fit, rect in pieces:
        modelled = roof_height(fit, rect, xy)
        # A cell of the outline sits on or just outside the rectangle: its height by the model
        # is the eave's where the rectangle's nearest edge is an eave.
        near |= np.abs(modelled - fit.eave_m) <= EDGE_NEAR_M
    if not near.any():
        return None
    return float(np.median(hh[near]))


def roughness(
    h: NDArray[np.float64], cells: NDArray[np.bool_], half: int = 2
) -> NDArray[np.float64]:
    """Each cell's roughness (EVAL_REPORT 185): the root-mean-square residual of a plane fitted
    by least squares to the heights ``h`` of ``cells`` in the square of ``2 * half + 1`` cells
    round it (the cell's own included), NaN where fewer than :data:`ROUGH_MIN_CELLS` of them
    are ``cells`` or the cell is not one. A roof's face is a plane, so its cells read the
    whole-metre rounding alone (about 0.29 m) and a ridge or a hip a little more; a crown's
    are a dome, a bump or noise. The planarity test of the lidar shell
    (:data:`basis.geo.shell.PLANAR_STD_M`, after lasclassify's ``-planar``) on a grid."""
    out = np.full(h.shape, np.nan)
    ok = cells & np.isfinite(h)
    nx, ny = h.shape
    square = np.meshgrid(np.arange(-half, half + 1), np.arange(-half, half + 1), indexing="ij")
    di, dj = square[0].ravel(), square[1].ravel()
    for i, j in zip(*np.nonzero(ok), strict=True):
        wi, wj = i + di, j + dj
        inside = (wi >= 0) & (wi < nx) & (wj >= 0) & (wj < ny)
        wi, wj, oi, oj = wi[inside], wj[inside], di[inside], dj[inside]
        use = ok[wi, wj]
        if int(use.sum()) < ROUGH_MIN_CELLS:
            continue
        zz = h[wi[use], wj[use]]
        a = np.column_stack([np.ones(len(zz)), oi[use], oj[use]]).astype(np.float64)
        coef, *_ = np.linalg.lstsq(a, zz, rcond=None)
        out[i, j] = float(np.sqrt(np.mean((zz - a @ coef) ** 2)))
    return out


def _robust_fit(
    fit: RoofFit,
    xy: NDArray[np.float64],
    h: NDArray[np.float64],
    rectangle: Sequence[Point],
    share: float,
) -> RoofFit:
    """A primitive refitted without the cells far off it (EVAL_REPORT 185): the trim a wing
    of :func:`fit_compound` gets (cells over :data:`TRIM_M` or 2.5 times the residual off the
    fit left out, up to :data:`TRIMS` times), kept only where at least ``share`` of the cells
    stay on it (the inlier share of RANSAC; a roof that is mostly something else is not this
    one: the trim stops before it would leave fewer). Otherwise the first fit, as it was."""
    best = fit
    for _ in range(TRIMS):
        off = np.abs(h - roof_height(best, rectangle, xy))
        near = off <= max(TRIM_M, 2.5 * best.rms_m)
        if near.sum() < max(6, share * len(h)) or near.sum() == len(near):
            break
        refit = fit_roof(xy[near], h[near], rectangle)
        if refit is None:
            break
        best = refit
    return best


def cut_sides(record: Mapping[str, Any], pin: tuple[float, float] | None = None) -> tuple[str, ...]:
    """The sides of the grid read so far that the building under the pin runs to, for the
    capture to read further (:func:`basis.capture.surface.band`); empty when it does not, or
    when there is no building to follow."""
    shell = derive(record, pin)
    return shell.cut_sides if shell.code == E.AERIAL_CUT else ()


def derive(
    record: Mapping[str, Any],
    pin: tuple[float, float] | None = None,
    *,
    how: OutlineHow = "regular",
    ground: GroundHow = "plane",
    compound: bool = True,
    keep: bool = True,
    open_cells: int = OPEN_CELLS,
    raised_m: float = RAISED_M,
    rim_cells: int = RIM_CELLS,
    eave_from: EaveFrom = "fit",
    keep_margin_m: float | None = None,
    snap_m: float = 0.0,
    rough_m: float | None = None,
    rough_use: RoughUse = "fit",
    robust_share: float | None = None,
    keep_always: bool = False,
    on_refusal: bool = False,
) -> EarthShell:
    """The outside read from a stored grid (module doc). ``pin``: (lat, lon), default the
    grid's target. ``how``: the outline (:func:`_outline`); ``ground``: a plane or one level
    (module doc, step 1); ``compound``: a roof no primitive fits is tried as two or three
    wings (:func:`fit_compound`); ``keep``: a building cut by the grid's edge or larger than
    the footprint on record the capture centred on is kept to it (:func:`_keep_to_footprint`).

    The fixes EVAL_REPORT 179 measured, each off at its default (the frozen method of section
    176): ``raised_m``, the height above the ground a raised cell stands (:data:`RAISED_M`);
    ``rim_cells``, the rings of the building's edge cells left out of the roof's fit
    (:data:`RIM_CELLS`; the mesh rounds a roof's edge down, section 176.6, h013);
    ``eave_from``, the eave from the fitted primitive (``fit``) or from the outermost ring of
    raised cells the primitive puts at its eave (``edge``, :func:`_edge_eave`);
    ``keep_margin_m``, the margin of the footprint rule (default the lidar's 2 m).

    The candidates EVAL_REPORT 185 measured against wings and trees, each off at its default:
    ``snap_m``, cut positions of a compound roof closer than this taken as one
    (:func:`_snapped`); ``rough_m``, cells rougher than this (:func:`roughness`) left out of
    the roof's fit (``rough_use="fit"``) or of the building (``"mask"``); ``robust_share``, a
    single primitive refitted without the cells far off it (as a wing is), kept where at
    least this share of the cells stays; ``keep_always``, the building kept to the footprint
    on record whenever there is one; ``on_refusal``, the candidates tried only where the
    method without them reads the building and refuses its roof (a draft it makes is never
    changed)."""
    from scipy import ndimage

    candidates = snap_m > 0 or rough_m is not None or robust_share is not None or keep_always
    if on_refusal and candidates:
        plain = derive(
            record,
            pin,
            how=how,
            ground=ground,
            compound=compound,
            keep=keep,
            open_cells=open_cells,
            raised_m=raised_m,
            rim_cells=rim_cells,
            eave_from=eave_from,
            keep_margin_m=keep_margin_m,
        )
        if plain.code is not None or plain.roof_kind is not None:
            return plain

    try:
        grid = grid_of(record, pin)
    except GridError as exc:
        return _refused(E.AERIAL_SURFACE_UNREAD, "building", str(exc))
    z, step = grid.z, grid.step_m
    read = np.isfinite(z)
    share = float(read.mean())
    if share < MIN_READ_SHARE:
        return _refused(
            E.AERIAL_SURFACE_UNREAD,
            "building",
            f"the surface height was read at {share:.0%} of the points (under "
            f"{MIN_READ_SHARE:.0%})",
            read_share=round(share, 3),
        )
    ri, rj = np.nonzero(read)
    gi_all, gj_all = np.meshgrid(np.arange(z.shape[0]), np.arange(z.shape[1]), indexing="ij")
    all_xy = grid.xy(gi_all, gj_all)
    if ground == "plane":
        plane = _lower_envelope(grid.xy(ri, rj), z[ri, rj])
    else:
        plane = (float(np.nanpercentile(z, 10)), 0.0, 0.0)
    mask: NDArray[np.bool_] | None = None
    seed: tuple[int, int] | None = None
    for _ in range(2):  # the ground from the low points, then from the ring round the building
        under = plane[0] + plane[1] * all_xy[..., 0] + plane[2] * all_xy[..., 1]
        raised = read & (z - under >= raised_m)
        seed = _seed(grid, raised)
        if seed is None:
            return _refused(
                E.AERIAL_NO_BUILDING,
                "building",
                f"nothing stands {raised_m:g} m above the ground within {SEED_REACH_M:g} m "
                "of the pin on the 3D surface",
                ground_m=round(_plane_at(plane, np.asarray([grid.pin_m], dtype=np.float64))[0], 2),
                read_share=round(share, 3),
            )
        mask = _component(raised, seed)
        ring = _ring(mask, step) & read & ~raised
        if int(ring.sum()) >= MIN_RING_CELLS:
            if ground == "plane":
                # The slope from all the ground away from the building (a narrow ring of
                # whole-metre steps reads a slope short: 12 % for 15 % on the synthetic lot),
                # its level from the ring round it.
                away = read & ~ndimage.binary_dilation(
                    mask, iterations=max(1, round(RING_M[0] / step))
                )
                flat = away & (np.abs(z - under) <= 1.0)
                gi, gj = np.nonzero(flat)
                if len(gi) >= MIN_RING_CELLS:
                    plane = _plane_fit(grid.xy(gi, gj), z[gi, gj])
                ri2, rj2 = np.nonzero(ring)
                offset = float(np.median(z[ri2, rj2] - _plane_at(plane, grid.xy(ri2, rj2))))
                plane = (plane[0] + offset, plane[1], plane[2])
            else:
                plane = (float(np.median(z[ring])), 0.0, 0.0)
    assert mask is not None and seed is not None
    kept: dict[str, Any] | None = None
    if keep:
        found = _keep_to_footprint(
            grid, record.get("footprint"), raised, mask, margin_m=keep_margin_m, always=keep_always
        )
        if found is not None:
            mask, kept = found
    rough: NDArray[np.bool_] | None = None
    if rough_m is not None:
        final = plane[0] + plane[1] * all_xy[..., 0] + plane[2] * all_xy[..., 1]
        rough_of = roughness(z - final, raised)
        rough = np.isfinite(rough_of) & (rough_of > rough_m)
        if rough_use == "mask":
            smooth = mask & ~rough
            start = _seed(grid, smooth)
            if start is not None:
                mask = _component(smooth, start)
    if open_cells > 0:
        # Strips under about 1.8 m wide (a fence, a hedge, a wall along the house) are not the
        # roof: opened off with a square (which leaves a rectangle's corners as they are), the
        # part under the pin kept (section 176.5, h016's fence).
        square = np.ones((2 * open_cells + 1,) * 2)
        opened = np.asarray(ndimage.binary_opening(mask, structure=square), dtype=bool)
        # Grown back by the same, only into the building's own cells: the steps of a turned
        # house's edges come back, a strip keeps one cell where it joins (a geodesic dilation).
        opened |= mask & np.asarray(ndimage.binary_dilation(opened, structure=square), dtype=bool)
        start = _seed(grid, opened)
        if start is not None:
            mask = _component(opened, start)
    raised_cells = int(mask.sum())
    ii, jj = np.nonzero(mask)
    xy = grid.xy(ii, jj)
    under_cells = _plane_at(plane, xy)
    # The ground's height is the plane's under the building's middle.
    ground_m = float(_plane_at(plane, xy.mean(axis=0, keepdims=True))[0])
    slope = math.hypot(plane[1], plane[2])
    base: dict[str, Any] = {
        "ground_m": round(ground_m, 2),
        "raised_cells": raised_cells,
        "read_share": round(share, 3),
        "ground_slope_pct": round(100 * slope, 1),
        "ground_plane": (round(plane[0], 3), round(plane[1], 5), round(plane[2], 5)),
        "kept_to_footprint": kept,
    }
    if slope > MAX_GROUND_SLOPE:
        return _refused(
            E.AERIAL_NO_BUILDING,
            "building",
            f"the ground round the building falls {100 * slope:.0f} % (over "
            f"{100 * MAX_GROUND_SLOPE:.0f} %): not a lot the surface can be read on",
            **base,
        )
    sides = tuple(
        side
        for side, edge in (
            ("west", mask[0, :]),
            ("east", mask[-1, :]),
            ("south", mask[:, 0]),
            ("north", mask[:, -1]),
        )
        if edge.any()
    )
    if sides:
        return _refused(
            E.AERIAL_CUT,
            "building",
            "the raised surface under the pin runs to the edge of the area read: it may be cut "
            "there, or be joined to a neighbour's roof or a tree",
            cut_sides=sides,
            **base,
        )
    h = z[ii, jj] - under_cells
    # The building's cells include points the reader could not read where they are inside it
    # (its holes are filled, :func:`_component`): they are the building's for the outline but
    # have no height (EVAL_REPORT 179's live run: one unread point inside the roof made every
    # height below NaN and the capture crashed). Heights come from the cells read.
    has_height = np.isfinite(h)
    # The outline traced on the cells of the target plane, then brought to the eave's plane.
    west = (grid.i0 - 0.5) * step
    south = (grid.j0 - 0.5) * step
    traced = _outline(mask, xy, west, south, step, how)
    if len(traced) < 3:
        return _refused(
            E.AERIAL_NO_BUILDING, "building", "the raised cells make no outline", **base
        )
    # Every point at height above the camera's target is seen nearer the centre (module doc).
    above = z[ii, jj] - grid.target_alt_m
    seen = xy * ((grid.range_m - above) / grid.range_m)[:, None]
    # The roof's rectangle on the traced outline (its cell edges, not the cells' centres, which
    # sit half a cell inside the edge), brought to the plane of the cells' median height.
    first = (
        grid.range_m - (float(np.median(z[ii, jj][has_height])) - grid.target_alt_m)
    ) / grid.range_m
    rectangle = ol.min_area_rectangle(np.asarray(_scaled(traced, first)))
    interior = (
        np.asarray(ndimage.binary_erosion(mask, iterations=rim_cells), dtype=bool)[ii, jj]
        & has_height
    )
    if rough is not None and rough_use == "fit":
        interior &= ~rough[ii, jj]
    fit = fit_roof(seen[interior], h[interior], rectangle) if interior.sum() >= 6 else None
    if robust_share is not None and fit is not None and fit.rms_m > MAX_FIT_RMS_M:
        fit = _robust_fit(fit, seen[interior], h[interior], rectangle, robust_share)
    # No one primitive fits: the roof's wings, each its own (an L, a T; section 176.5).
    pieces: list[Piece] | None = None
    if compound and how == "regular" and interior.sum() >= 12:
        pieces = fit_compound(seen[interior], h[interior], _scaled(traced, first), snap_m=snap_m)
        if pieces and fit is not None and fit.rms_m <= MAX_FIT_RMS_M:
            # Both fit: the wings only where they explain the heights better for their extra
            # parameters (BIC; a flat block over an L fits within the limit, section 176.5).
            if _bic([fit]) <= _bic([p.fit for p in pieces]):
                pieces = None
    main = max(pieces, key=lambda p: p.plan_m2) if pieces else None
    eave_guess = (
        main.fit.eave_m if main else (fit.eave_m if fit else float(np.median(h[has_height])))
    )
    eave_above_target = eave_guess + ground_m
    factor = (grid.range_m - (eave_above_target - grid.target_alt_m)) / grid.range_m
    roof_m = ol.ccw(_scaled(traced, factor))
    plan = abs(ol.signed_area(roof_m))
    to_lonlat = [lonlat(grid.lat, grid.lon, x, y) for x, y in roof_m]
    if plan < MIN_PLAN_M2:
        return _refused(
            E.AERIAL_NO_BUILDING,
            "building",
            f"the raised surface under the pin is {plan:.0f} m2 (under {MIN_PLAN_M2:g} m2: "
            "not a house)",
            **base,
            roof_outline=to_lonlat,
            roof_plan_m2=round(plan, 2),
        )
    refusals: list[tuple[str, str, str]] = []
    walls_m = ol.grow(roof_m, -OVERHANG_M)
    perimeter = _ring_length(walls_m) if walls_m else None
    if not walls_m:
        refusals.append(
            ("walls", E.AERIAL_ROOF_UNFIT, "the walls inside the roof's edge make no ring")
        )
    fit_record: dict[str, Any] | None = None
    eave = ridge = pitch = area = gutter = None
    kind: RoofKind | None = None
    eaves: list[list[list[float]]] = []
    if pieces and main:
        kind, eave, pitch, area, ridge, gutter, eaves, fit_record = _compound_roof(
            pieces, main, roof_m, factor / first, plan, grid, refusals
        )
    elif fit is None:
        refusals.append(
            ("roof", E.AERIAL_ROOF_UNFIT, "too few cells inside the outline to fit a roof")
        )
    else:
        fit_record = {
            "kind": fit.kind,
            "rms_m": round(fit.rms_m, 3),
            "rms_by_kind": fit.rms_by_kind,
            "cells": fit.cells,
            "eave_m": round(fit.eave_m, 3),
            "slope": round(fit.slope, 4),
            "ridge_across": fit.across,
        }
        if fit.rms_m > MAX_FIT_RMS_M:
            refusals.append(
                (
                    "roof",
                    E.AERIAL_ROOF_UNFIT,
                    f"no simple roof fits the surface (residual {fit.rms_m:.2f} m, over "
                    f"{MAX_FIT_RMS_M:g} m): the roof is not one gable, hip or flat block, "
                    "nor two or three wings of them",
                )
            )
        elif not EAVE_M[0] <= fit.eave_m <= EAVE_M[1] or fit.pitch_deg > MAX_PITCH_DEG:
            refusals.append(
                (
                    "roof",
                    E.AERIAL_ROOF_UNFIT,
                    f"the fitted roof is not a house's (eave {fit.eave_m:.2f} m, pitch "
                    f"{fit.pitch_deg:.1f} degrees)",
                )
            )
        else:
            kind = fit.kind
            eave = fit.eave_m
            pitch = fit.pitch_deg
            along, span = fit.ridge(rectangle)
            ridge = eave + fit.slope * span / 2 if kind != "flat" else eave
            area = plan / math.cos(math.radians(pitch))
            ring_pts = list(roof_m)
            if kind == "flat":
                refusals.append(
                    ("gutter", E.AERIAL_ROOF_UNFIT, "a flat roof: no edge it slopes to")
                )
            else:
                theta = math.atan2(float(along[1]), float(along[0]))
                total = 0.0
                for k in range(len(ring_pts)):
                    a, b = ring_pts[k], ring_pts[(k + 1) % len(ring_pts)]
                    length = math.dist(a, b)
                    if length == 0:
                        continue
                    angle = math.atan2(b[1] - a[1], b[0] - a[0])
                    off = abs((angle - theta + math.pi / 2) % math.pi - math.pi / 2)
                    if kind == "hip" or math.degrees(off) <= EAVE_ALONG_DEG:
                        total += length
                        eaves.append(
                            [
                                lonlat(grid.lat, grid.lon, *a),
                                lonlat(grid.lat, grid.lon, *b),
                            ]
                        )
                gutter = total
    if eave_from == "edge" and eave is not None and kind is not None:
        parts: list[tuple[RoofFit, Sequence[Point]]] = (
            [(main.fit, main.rect)] if pieces and main else [(fit, rectangle)] if fit else []
        )
        edge = _edge_eave(mask, ii, jj, h, seen, parts)
        if edge is not None:
            if ridge is not None:
                ridge += edge - eave
            eave = edge
    # The building was read; a part that was not (``refusals``) waits on its own.
    return EarthShell(
        code=None,
        refusals=tuple(refusals),
        roof_outline=to_lonlat,
        wall_outline=[lonlat(grid.lat, grid.lon, x, y) for x, y in walls_m],
        roof_plan_m2=round(plan, 2),
        perimeter_m=None if perimeter is None else round(perimeter, 3),
        eave_m=None if eave is None else round(eave, 3),
        ridge_m=None if ridge is None else round(ridge, 3),
        pitch_deg=None if pitch is None else round(pitch, 2),
        roof_kind=kind,
        roof_area_m2=None if area is None else round(area, 2),
        eaves=eaves,
        gutter_m=None if gutter is None else round(gutter, 3),
        fit=fit_record,
        **base,
    )


__all__ = [
    "EarthShell",
    "Grid",
    "GridError",
    "Piece",
    "RoofFit",
    "cut_sides",
    "derive",
    "fit_compound",
    "fit_roof",
    "grid_of",
    "lonlat",
    "offset_m",
]
