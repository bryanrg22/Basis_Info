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

1. the ground: the 10th percentile of the grid, then the median of a ring 1 to 2.5 m outside
   the building;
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

RoofKind = Literal["flat", "gable", "hip"]
OutlineHow = Literal["regular", "cells", "squared"]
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

    @property
    def pitch_deg(self) -> float:
        return math.degrees(math.atan(self.slope))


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


def _ring(mask: NDArray[np.bool_], step: float) -> NDArray[np.bool_]:
    from scipy import ndimage

    inner = max(1, round(RING_M[0] / step))
    outer = max(inner + 1, round(RING_M[1] / step))
    near = ndimage.binary_dilation(mask, iterations=inner)
    far = ndimage.binary_dilation(mask, iterations=outer)
    return np.asarray(far & ~near, dtype=bool)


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
    for kind, d in (("gable", np.clip(dv, 0, None)), ("hip", np.clip(np.minimum(du, dv), 0, None))):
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
        kind=best,  # type: ignore[arg-type]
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


def derive(
    record: Mapping[str, Any],
    pin: tuple[float, float] | None = None,
    *,
    how: OutlineHow = "regular",
) -> EarthShell:
    """The outside read from a stored grid (module doc). ``pin``: (lat, lon), default the
    grid's target (the capture centres it on the pin). ``how``: the outline (:func:`_outline`)."""
    from scipy import ndimage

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
    ground = float(np.nanpercentile(z, 10))
    mask: NDArray[np.bool_] | None = None
    seed: tuple[int, int] | None = None
    for _ in range(2):  # the ground from the low points, then from the ring round the building
        raised = read & (z - ground >= RAISED_M)
        seed = _seed(grid, raised)
        if seed is None:
            return _refused(
                E.AERIAL_NO_BUILDING,
                "building",
                f"nothing stands {RAISED_M:g} m above the ground within {SEED_REACH_M:g} m "
                "of the pin on the 3D surface",
                ground_m=round(ground, 2),
                read_share=round(share, 3),
            )
        mask = _component(raised, seed)
        ring = _ring(mask, step) & read & ~raised
        if int(ring.sum()) >= MIN_RING_CELLS:
            ground = float(np.median(z[ring]))
    assert mask is not None and seed is not None
    raised_cells = int(mask.sum())
    base: dict[str, Any] = {
        "ground_m": round(ground, 2),
        "raised_cells": raised_cells,
        "read_share": round(share, 3),
    }
    if mask[0, :].any() or mask[-1, :].any() or mask[:, 0].any() or mask[:, -1].any():
        return _refused(
            E.AERIAL_CUT,
            "building",
            "the raised surface under the pin runs to the edge of the area read: it may be cut "
            "there, or be joined to a neighbour's roof or a tree",
            **base,
        )
    ii, jj = np.nonzero(mask)
    xy = grid.xy(ii, jj)
    h = z[ii, jj] - ground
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
    first = (grid.range_m - (float(np.median(z[ii, jj])) - grid.target_alt_m)) / grid.range_m
    rectangle = ol.min_area_rectangle(np.asarray(_scaled(traced, first)))
    interior = np.asarray(ndimage.binary_erosion(mask), dtype=bool)[ii, jj]
    fit = fit_roof(seen[interior], h[interior], rectangle) if interior.sum() >= 6 else None
    eave_above_target = (fit.eave_m if fit is not None else float(np.median(h))) + ground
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
    if fit is None:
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
        }
        if fit.rms_m > MAX_FIT_RMS_M:
            refusals.append(
                (
                    "roof",
                    E.AERIAL_ROOF_UNFIT,
                    f"no simple roof fits the surface (residual {fit.rms_m:.2f} m, over "
                    f"{MAX_FIT_RMS_M:g} m): the roof is not one gable, hip or flat block",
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
            r = np.asarray(rectangle)
            short = min(float(np.hypot(*(r[1] - r[0]))), float(np.hypot(*(r[3] - r[0]))))
            ridge = eave + fit.slope * short / 2 if kind != "flat" else eave
            area = plan / math.cos(math.radians(pitch))
            ring_pts = list(roof_m)
            if kind == "flat":
                refusals.append(
                    ("gutter", E.AERIAL_ROOF_UNFIT, "a flat roof: no edge it slopes to")
                )
            else:
                e1, e2 = r[1] - r[0], r[3] - r[0]
                along = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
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
    "RoofFit",
    "derive",
    "fit_roof",
    "grid_of",
    "lonlat",
    "offset_m",
]
