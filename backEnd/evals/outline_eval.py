"""``python -m evals.outline_eval``: score roof outlines drawn from 3DEP lidar as shapes, against
true outlines, and compare ways of drawing them side by side on the same buildings.

EVAL_REPORT 105 scored only the shell's totals (perimeter, wall face, gutter) on six houses; it
never asked whether the outline is the right shape. This harness does.

**The truth.**

* *Fairfax* (:mod:`evals.site_truth`): every parcel keeps the county's building outlines near it
  (``buildings``: roof edges as the county drew them, 2017 planimetric capture updated from the
  2022/2023 EagleView orthophotos). The parcel's house is the largest outline whose centre lies
  on it (:func:`evals.outline_points.house_outline`); the 3DEP points over the parcel are cached
  privately by :mod:`evals.outline_points`. Scored as shapes: :func:`shape_metrics`.
* *HABS* (:mod:`evals.measure_truth`, EVAL_REPORT 103): measured drawings, dimensions only, no
  georeferenced polygon: the drawn roof plan's area where the drawing gives it, and the walls
  (the outline less the 18 in overhang prior) against the plan's perimeter and long side; then
  the section-105 quantities (wall perimeter, wall face, gutter) recomputed through the shell's
  own functions on each candidate outline (:func:`downstream`).

**The candidates** (:data:`CANDIDATES`), each a pure function of the building's points and
cells (:class:`Building`) to a ring, in :mod:`basis.geo.outline`; ``grid-0.5`` is today's outline
exactly (checked: :func:`trace_cells` of the rebuilt mask equals ``shell.derive``'s
``roof_outline_m`` on every building, a case per building). The building's points and cells
are production's (:func:`rebuild`: ``shell.derive``'s step 1 replayed with its own helpers), so
only the outline step differs between candidates.

**The metrics** (:func:`shape_metrics`), all in ground metres on the plane east and north of the
pin (``shell.derive``'s frame): intersection over union (exact polygon intersection by Green's
theorem, :func:`intersection_area`); boundary distance both ways (each boundary sampled every
``SAMPLE_M``, the distance to the other boundary: mean, 95th percentile and worst per direction,
the pooled mean and 95th percentile, the worst of both = the Hausdorff distance); PoLiS (Avbelj,
Mueller and Bamler 2015: the mean of each polygon's corners' distance to the other's boundary,
averaged both ways); plan area and perimeter error in percent of the truth; corners (turns of at
least ``CORNER_DEG``) and their ratio to the truth's; the centroid offset east and north; and the
CPU seconds the candidate took (``time.process_time``, the outline step only).

Free: no model, no paid call. Every run leaves a record under
``$BASIS_EVAL_DATA_DIR/verification/outline_eval/v1/``.

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_eval \\
        --out "$BASIS_EVAL_DATA_DIR/predictions/outline_eval_<date>" \\
        --fairfax "$BASIS_EVAL_DATA_DIR/site_truth/lidar" \\
        --habs "$BASIS_EVAL_DATA_DIR/measure_truth/geo"
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.errors.codes import E
from basis.geo import lidar, shell
from basis.geo import outline as ol
from basis.geo.geometry import to_mercator
from evals import measure_points, record
from evals import measure_truth as mt
from evals import site_truth as st
from evals.outline_points import buildings_of, house_outline, interior_point

COMPONENT: Final = "outline_eval"
VERSION: Final = "v1"
SAMPLE_M: Final = 0.05
CORNER_DEG: Final = 15.0
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT
# The fine grid is used where a 0.25 m cell holds as many roof points on average as production's
# 0.5 m cell did at the density EVAL_REPORT 101 chose it on (3.4 a m2: 0.85 a cell): 13.6 a m2.
FINE_CELL_M: Final = 0.25
FINE_MIN_DENSITY: Final = 3.4 * (lidar.CELL_M / FINE_CELL_M) ** 2
# County outlines this close are parts of one house (they share edges; m).
CLUSTER_M: Final = 0.1
# The raster the union of a house's parts is traced on (m): a corner moves at most its diagonal.
UNION_CELL_M: Final = 0.025

Ring = list[tuple[float, float]]
Array = NDArray[np.float64]


# ------------------------------------------------------------------ polygon metrics


def _closed(ring: Sequence[tuple[float, float]]) -> Array:
    return np.asarray(ol.ccw(ring), dtype=np.float64)


def points_in(q: Array, ring: Array) -> NDArray[np.bool_]:
    """Even-odd test of every point of ``q`` against the ring."""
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


def distance_to(q: Array, ring: Array) -> tuple[Array, NDArray[np.int64]]:
    """Each point's distance to the ring's boundary, and the edge that is nearest."""
    a = ring
    b = np.roll(ring, -1, axis=0)
    d = b - a
    dd = np.maximum((d * d).sum(axis=1), 1e-300)
    rel = q[:, None, :] - a[None, :, :]
    t = np.clip((rel * d[None, :, :]).sum(axis=2) / dd[None, :], 0.0, 1.0)
    foot = a[None, :, :] + t[:, :, None] * d[None, :, :]
    dist = np.hypot(q[:, None, 0] - foot[:, :, 0], q[:, None, 1] - foot[:, :, 1])
    k = np.argmin(dist, axis=1)
    return dist[np.arange(len(q)), k], k


def _cuts(p: Array, r: Array, other: Array) -> list[Array]:
    """Per edge of a ring (start ``p``, vector ``r``): the sorted parameters in [0, 1] where
    the other ring's edges cross or touch it (collinear overlaps give their ends)."""
    q = other
    s = np.roll(other, -1, axis=0) - other
    out = []
    for k in range(len(p)):
        pk, rk = p[k], r[k]
        den = rk[0] * s[:, 1] - rk[1] * s[:, 0]
        qp = q - pk
        ts = [0.0, 1.0]
        scale = max(float(np.hypot(*rk)), 1e-12)
        par = np.abs(den) <= 1e-12 * scale * np.maximum(np.hypot(s[:, 0], s[:, 1]), 1e-12)
        nz = ~par
        t = (qp[nz, 0] * s[nz, 1] - qp[nz, 1] * s[nz, 0]) / den[nz]
        u = (qp[nz, 0] * rk[1] - qp[nz, 1] * rk[0]) / den[nz]
        hit = (t >= -1e-12) & (t <= 1 + 1e-12) & (u >= -1e-12) & (u <= 1 + 1e-12)
        ts += list(np.clip(t[hit], 0.0, 1.0))
        rr = float(rk @ rk)
        for j in np.nonzero(par)[0]:
            # Collinear: both ends of the other edge projected, when on the line.
            cross = qp[j, 0] * rk[1] - qp[j, 1] * rk[0]
            if abs(cross) > 1e-9 * scale:
                continue
            for end in (q[j], q[j] + s[j]):
                tt = float((end - pk) @ rk) / rr
                if 0.0 < tt < 1.0:
                    ts.append(tt)
        out.append(np.unique(np.asarray(ts)))
    return out


def _inside_pieces(a: Array, b: Array, *, keep_same_direction: bool) -> float:
    """Twice the signed area contribution (shoelace terms) of the pieces of ``a``'s boundary
    inside ``b``: strictly inside, or on ``b``'s boundary running the same way when
    ``keep_same_direction``."""
    r = np.roll(a, -1, axis=0) - a
    total = 0.0
    scale = float(np.hypot(*(a.max(axis=0) - a.min(axis=0)))) or 1.0
    eps = 1e-9 * scale
    for k, ts in enumerate(_cuts(a, r, b)):
        t0, t1 = ts[:-1], ts[1:]
        good = t1 - t0 > 1e-12
        t0, t1 = t0[good], t1[good]
        if not len(t0):
            continue
        x0 = a[k] + t0[:, None] * r[k]
        x1 = a[k] + t1[:, None] * r[k]
        mid = (x0 + x1) / 2
        dist, edge = distance_to(mid, b)
        on = dist <= eps
        inside = points_in(mid, b) & ~on
        if keep_same_direction:
            sb = np.roll(b, -1, axis=0) - b
            same = (sb[edge] @ r[k]) > 0
            inside |= on & same
        x0, x1 = x0[inside], x1[inside]
        total += float(np.sum(x0[:, 0] * x1[:, 1] - x1[:, 0] * x0[:, 1]))
    return total


def intersection_area(
    a_ring: Sequence[tuple[float, float]], b_ring: Sequence[tuple[float, float]]
) -> float:
    """The exact area of the intersection of two simple polygons, by Green's theorem: the
    intersection's boundary is the part of each boundary inside the other (a stretch both share
    and run the same way counted once, a stretch they run opposite ways not at all), and its
    area is the shoelace sum over those pieces."""
    a, b = _closed(a_ring), _closed(b_ring)
    if len(a) < 3 or len(b) < 3:
        return 0.0
    origin = a.mean(axis=0)
    a, b = a - origin, b - origin
    twice = _inside_pieces(a, b, keep_same_direction=True) + _inside_pieces(
        b, a, keep_same_direction=False
    )
    return max(0.0, twice / 2.0)


def iou(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> float:
    inter = intersection_area(a, b)
    union = abs(ol.signed_area(a)) + abs(ol.signed_area(b)) - inter
    return inter / union if union > 0 else 0.0


def sample_boundary(ring: Array, step: float = SAMPLE_M) -> Array:
    """Points along the ring's boundary at most ``step`` apart, the corners included."""
    out = []
    n = len(ring)
    for k in range(n):
        a, b = ring[k], ring[(k + 1) % n]
        m = max(1, math.ceil(math.dist(a, b) / step))
        t = np.arange(m)[:, None] / m
        out.append(a + t * (b - a))
    return np.vstack(out)


def corners(ring: Sequence[tuple[float, float]], min_turn_deg: float = CORNER_DEG) -> int:
    """The corners where the boundary turns by at least ``min_turn_deg`` (a nearly straight
    run of short edges is no corner)."""
    p = _closed(ring)
    n = len(p)
    if n < 3:
        return 0
    d = np.roll(p, -1, axis=0) - p
    keep = np.hypot(d[:, 0], d[:, 1]) > 0
    d = d[keep]
    prev = np.roll(d, 1, axis=0)
    turn = np.degrees(
        np.abs(np.arctan2(prev[:, 0] * d[:, 1] - prev[:, 1] * d[:, 0], (prev * d).sum(axis=1)))
    )
    return int((turn >= min_turn_deg).sum())


def centroid(ring: Sequence[tuple[float, float]]) -> tuple[float, float]:
    p = _closed(ring)
    o = p[0]
    q = p - o
    x, y = q[:, 0], q[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    c = x * y1 - x1 * y
    a = c.sum() / 2
    if a == 0:
        m = p.mean(axis=0)
        return float(m[0]), float(m[1])
    return float((x + x1) @ c / (6 * a) + o[0]), float((y + y1) @ c / (6 * a) + o[1])


def perimeter(ring: Sequence[tuple[float, float]]) -> float:
    return shell.ring_perimeter(ring)


def shape_metrics(
    candidate: Sequence[tuple[float, float]], truth: Sequence[tuple[float, float]]
) -> dict[str, float]:
    """Every shape metric of a candidate ring against the true ring (module docstring)."""
    c, t = _closed(candidate), _closed(truth)
    cs, ts = sample_boundary(c), sample_boundary(t)
    c2t, _ = distance_to(cs, t)
    t2c, _ = distance_to(ts, c)
    both = np.concatenate([c2t, t2c])
    cv, _ = distance_to(c, t)
    tv, _ = distance_to(t, c)
    cl: Ring = [(float(x), float(y)) for x, y in c]
    tl: Ring = [(float(x), float(y)) for x, y in t]
    area_c, area_t = ol.signed_area(cl), ol.signed_area(tl)
    per_c, per_t = perimeter(cl), perimeter(tl)
    cc, tc = centroid(cl), centroid(tl)
    n_c, n_t = corners(cl), corners(tl)
    return {
        "iou": iou(cl, tl),
        "c2t_mean_m": float(c2t.mean()),
        "c2t_p95_m": float(np.percentile(c2t, 95)),
        "c2t_max_m": float(c2t.max()),
        "t2c_mean_m": float(t2c.mean()),
        "t2c_p95_m": float(np.percentile(t2c, 95)),
        "t2c_max_m": float(t2c.max()),
        "dist_mean_m": float(both.mean()),
        "dist_p95_m": float(np.percentile(both, 95)),
        "hausdorff_m": float(max(c2t.max(), t2c.max())),
        "polis_m": float(0.5 * cv.mean() + 0.5 * tv.mean()),
        "area_m2": area_c,
        "truth_area_m2": area_t,
        "area_pct": (area_c - area_t) / area_t * 100.0,
        "perimeter_m": per_c,
        "truth_perimeter_m": per_t,
        "perimeter_pct": (per_c - per_t) / per_t * 100.0,
        "corners": float(n_c),
        "truth_corners": float(n_t),
        "corner_ratio": n_c / n_t if n_t else math.nan,
        "centroid_east_m": cc[0] - tc[0],
        "centroid_north_m": cc[1] - tc[1],
    }


def shifted(ring: Sequence[tuple[float, float]], de: float, dn: float) -> Ring:
    return [(x + de, y + dn) for x, y in ring]


# ------------------------------------------------------------------ the building as derive sees it


@dataclass(frozen=True)
class Building:
    """One building's points and cells exactly as ``shell.derive`` found them, in ground metres
    east and north of the pin."""

    shell: shell.Shell
    mask: NDArray[np.bool_]
    west_m: float
    south_m: float
    roof_xy: Array  # the roof points on the building's cells (east, north)
    roof_xyz: Array
    planes: list[tuple[Array, float]]
    plane_of: NDArray[np.int64]
    ground: float
    classification: str

    @property
    def plan_m2(self) -> float:
        return float(self.mask.sum()) * lidar.CELL_M * lidar.CELL_M

    @property
    def density(self) -> float:
        """Roof points a square metre of the building's cells."""
        return len(self.roof_xy) / self.plan_m2

    @property
    def spacing(self) -> float:
        return ol.mean_spacing(len(self.roof_xy), self.plan_m2)


def rebuild(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    pieces: shell.Pieces = "all",
    old_classes: shell.OldClasses = "off",
    shift_m: tuple[float, float] = lidar.NO_SHIFT,
    wall_planes: shell.WallPlanes = "keep",
) -> Building | None:
    """``shell.derive``'s step 1 (the building's points and cells) and its planes and ground,
    replayed with the shell's own helpers and defaults; ``None`` where the shell refuses the
    building. :func:`check_rebuild` proves it matches derive's outline. ``pieces``,
    ``old_classes`` and ``shift_m`` are ``shell.derive``'s own (the defaults are its defaults):
    with them the building is the one the gather derives under ``GEO_SHELL_PIECES``,
    ``GEO_SHELL_OLD_CLASSES`` and ``GEO_LIDAR_DATUM`` (EVAL_REPORT 139). ``wall_planes`` is
    derive's too (``GEO_SHELL_WALL_PLANES``, EVAL_REPORT 150): it goes to both plane fits, the
    one that grows an own-classified roof's edge and the one the planes are read from."""
    from scipy import ndimage

    s = shell.derive(
        points,
        lon,
        lat,
        box,
        pieces=pieces,
        old_classes=old_classes,
        shift_m=shift_m,
        wall_planes=wall_planes,
    )
    if not s.roof_outline_m or s.code == E.GEO_SHELL_UNDER_TREES:
        return None
    k = math.cos(math.radians(lat))
    xmin, ymin, xmax, ymax = box
    inside = (points.x >= xmin) & (points.x <= xmax) & (points.y >= ymin) & (points.y <= ymax)
    x, y, z, cls = points.x[inside], points.y[inside], points.z[inside], points.cls[inside]
    rn, nr = points.return_number[inside], points.number_of_returns[inside]
    cx, cy = to_mercator(lon, lat)
    cx, cy = cx - shift_m[0] / k, cy - shift_m[1] / k  # the pin in the points' frame
    east, north = (x - cx) * k, (y - cy) * k
    west_m, south_m = (xmin - cx) * k, (ymin - cy) * k
    width, height = (xmax - xmin) * k, (ymax - ymin) * k
    cell = lidar.CELL_M
    nx = max(1, math.ceil(width / cell))
    ny = max(1, math.ceil(height / cell))
    neck_cells = int(round(shell.NECK_M / cell))
    ci = np.clip(((east - west_m) / cell).astype(np.int64), 0, nx - 1)
    cj = np.clip(((north - south_m) / cell).astype(np.int64), 0, ny - 1)

    def component(sel: NDArray[np.bool_]) -> tuple[NDArray[np.bool_], float] | None:
        if not sel.any():
            return None
        return shell._grid_component(
            east[sel],
            north[sel],
            west=west_m,
            south=south_m,
            nx=nx,
            ny=ny,
            neck_cells=neck_cells,
            pieces=pieces,
        )

    is_b = cls == lidar.BUILDING
    found = component(is_b)
    roof_pts: NDArray[np.bool_] = is_b
    chosen = "lidar"
    if found is None:
        own = shell.own_roof_points(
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
            old_classes=old_classes,
        )
        if own is None:
            return None
        found = component(own.roof)
        chosen, roof_pts = "own", own.roof
        if found is not None:
            seed_mask = found[0]
            seed = own.roof & seed_mask[ci, cj]
            pts0 = np.column_stack([east[seed], north[seed], z[seed]])
            planes0, plane_of0 = shell._planes_on(pts0, wall_planes=wall_planes)
            if planes0:
                cells0 = shell._cell_planes(seed_mask, ci[seed], cj[seed], plane_of0, len(planes0))
                zone = ndimage.binary_dilation(
                    seed_mask, iterations=int(round(shell.GROW_M / cell))
                )
                near = own.above & ~own.roof & zone[ci, cj]
                idx = np.nonzero(near)[0]
                if idx.size:
                    _, (ii, jj) = ndimage.distance_transform_edt(cells0 < 0, return_indices=True)
                    q = cells0[ii[ci[idx], cj[idx]], jj[ci[idx], cj[idx]]]
                    normal = np.array([planes0[int(v)][0] for v in q])
                    offset = np.array([planes0[int(v)][1] for v in q])
                    p3 = np.column_stack([east[idx], north[idx], z[idx]])
                    on_plane = np.abs((p3 * normal).sum(axis=1) - offset) <= shell.PLANE_DISTANCE_M
                    add = np.zeros(len(east), dtype=bool)
                    add[idx[on_plane]] = True
                    if add.any():
                        regrown = component(own.roof | add)
                        if regrown is not None:
                            found, roof_pts = regrown, own.roof | add
    if found is None:
        return None
    mask = found[0]
    on = roof_pts & mask[ci, cj]
    near_ring = ndimage.binary_dilation(mask, iterations=int(lidar.GROUND_RING_M[1] / cell))
    close_ring = ndimage.binary_dilation(mask, iterations=int(lidar.GROUND_RING_M[0] / cell))
    is_g = (cls == lidar.GROUND) & (near_ring & ~close_ring)[ci, cj]
    if not is_g.any():
        return None
    ground = float(np.median(z[is_g]))
    pts = np.column_stack([east[on], north[on], z[on]])
    planes, plane_of = shell._planes_on(pts, wall_planes=wall_planes)
    return Building(
        shell=s,
        mask=mask,
        west_m=west_m,
        south_m=south_m,
        roof_xy=pts[:, :2].copy(),
        roof_xyz=pts,
        planes=planes,
        plane_of=plane_of,
        ground=ground,
        classification=chosen,
    )


def check_rebuild(b: Building) -> bool:
    """Whether the rebuilt cells give derive's own outline, corner for corner (exact)."""
    ring = ol.trace_cells(b.mask, west=b.west_m, south=b.south_m, cell=lidar.CELL_M)
    return ring == [tuple(p) for p in b.shell.roof_outline_m]


# ------------------------------------------------------------------ the candidates


def direction_mbr(b: Building) -> float:
    """The building's direction: the minimum-area rectangle's, mod 90 degrees."""
    rect = ol.min_area_rectangle(b.roof_xy)
    return ol.dominant_direction(rect) if rect else 0.0


def direction_lines(b: Building) -> float:
    """The building's direction from the lines fitted to its alpha shape's boundary."""
    return ol.dominant_direction(ol.fit_lines(ol.alpha_shape(b.roof_xy, 2 * b.spacing)))


def direction_today(b: Building) -> float:
    """The building's direction from today's outline's edges."""
    return ol.dominant_direction(list(b.shell.roof_outline_m))


def building_direction(b: Building) -> float:
    """The direction the turned grid and the squaring use: the fitted lines' (the closest to
    the county outlines' own direction in the first run: mean 1.5 degrees against 4.3 for the
    minimum-area rectangle and 3.0 for today's edges), the rectangle's where no line was
    fitted."""
    lines = ol.fit_lines(ol.alpha_shape(b.roof_xy, 2 * b.spacing))
    return ol.dominant_direction(lines) if len(lines) >= 3 else direction_mbr(b)


def _today(b: Building) -> Ring:
    return ol.trace_cells(b.mask, west=b.west_m, south=b.south_m, cell=lidar.CELL_M)


def _fine(b: Building, *, always: bool) -> Ring:
    if not always and b.density < FINE_MIN_DENSITY:
        return _today(b)
    return ol.grid_outline(b.roof_xy, cell=FINE_CELL_M)


def _turned(b: Building) -> Ring:
    return ol.grid_outline(b.roof_xy, theta=building_direction(b))


def _alpha(b: Building, k: float, *, simplify: bool = True) -> Ring:
    ring = ol.alpha_shape(b.roof_xy, k * b.spacing)
    if not simplify or len(ring) < 3:
        return ring
    simple = lidar.simplify_ring(ring, lidar.OUTLINE_TOLERANCE_M)
    return simple if len(simple) >= 3 and ol._valid(simple) else ring


def _lines(b: Building) -> Ring:
    return ol.fit_lines(ol.alpha_shape(b.roof_xy, 2 * b.spacing))


def _regular(make: Callable[[Building], Ring]) -> Callable[[Building], Ring]:
    def run(b: Building) -> Ring:
        ring = make(b)
        return ol.regularize(ring, building_direction(b)) if ring else ring

    return run


@dataclass(frozen=True)
class Candidate:
    id: str
    name: str
    run: Callable[[Building], Ring]
    diagnostic: bool = False


CANDIDATES: Final[tuple[Candidate, ...]] = (
    Candidate("grid-0.5", "Today: 0.5 m north-up cells traced, Douglas-Peucker 0.71 m", _today),
    Candidate(
        "grid-0.25",
        f"0.25 m north-up cells (where roof points >= {FINE_MIN_DENSITY:g}/m2, else today's)",
        lambda b: _fine(b, always=False),
    ),
    Candidate(
        "grid-0.25-always",
        "0.25 m north-up cells on every building (diagnostic)",
        lambda b: _fine(b, always=True),
        diagnostic=True,
    ),
    Candidate("grid-0.5-turned", "0.5 m cells laid along the building's direction", _turned),
    Candidate(
        "alpha-1.5L",
        "Alpha shape, radius 1.5 x point spacing, Douglas-Peucker 0.71 m",
        lambda b: _alpha(b, 1.5),
    ),
    Candidate(
        "alpha-2L",
        "Alpha shape, radius 2 x point spacing, Douglas-Peucker 0.71 m",
        lambda b: _alpha(b, 2.0),
    ),
    Candidate(
        "alpha-3L",
        "Alpha shape, radius 3 x point spacing, Douglas-Peucker 0.71 m",
        lambda b: _alpha(b, 3.0),
    ),
    Candidate(
        "alpha-2L-raw",
        "Alpha shape, radius 2 x point spacing, every boundary point (diagnostic)",
        lambda b: _alpha(b, 2.0, simplify=False),
        diagnostic=True,
    ),
    Candidate(
        "box",
        "Minimum-area rectangle of the roof points (floor)",
        lambda b: ol.min_area_rectangle(b.roof_xy),
    ),
    Candidate(
        "grid-0.5+square", "Today's outline squared to the building's direction", _regular(_today)
    ),
    Candidate("grid-0.5-turned+square", "Turned cells, squared", _regular(_turned)),
    Candidate(
        "alpha-2L+square", "Alpha shape 2 x spacing, squared", _regular(lambda b: _alpha(b, 2.0))
    ),
    Candidate("lines", "Lines fitted to the alpha shape's boundary points, intersected", _lines),
    Candidate("lines+square", "Fitted lines, squared", _regular(_lines)),
)


def run_candidates(
    b: Building, candidates: Sequence[Candidate] = CANDIDATES
) -> dict[str, tuple[Ring, float, bool]]:
    """Each candidate's ring, its CPU seconds and whether squaring fell back to the input."""
    out: dict[str, tuple[Ring, float, bool]] = {}
    for c in candidates:
        started = time.process_time()
        ring = c.run(b)
        seconds = time.process_time() - started
        fell_back = False
        if c.id.endswith("+square") and ring:
            # A squared ring has only right-angled turns; the fallback is the input itself.
            fell_back = not _right_angled(ring)
        out[c.id] = ([(float(x), float(y)) for x, y in ring], seconds, fell_back)
    return out


def _right_angled(ring: Ring) -> bool:
    p = np.asarray(ring)
    d = np.roll(p, -1, axis=0) - p
    prev = np.roll(d, 1, axis=0)
    cos = (prev * d).sum(axis=1) / np.maximum(
        np.hypot(prev[:, 0], prev[:, 1]) * np.hypot(d[:, 0], d[:, 1]), 1e-12
    )
    return bool(np.all(np.abs(cos) < 1e-6))


# ------------------------------------------------------------------ downstream: the 105 quantities


def downstream(
    b: Building, ring: Sequence[tuple[float, float]], overhang_m: float = shell.OVERHANG_PRIOR_M
) -> dict[str, float | None]:
    """The section-105 quantities ``shell.derive`` computes from the roof outline, with
    ``ring`` in its place and everything else production's: the walls (mitred offset, raster
    where it folds), their perimeter, area and long side; the eaves and rakes and the gutter;
    the main eave; the wall face (perimeter x main eave, the 5th percentile where no eave)."""
    roof = [(float(x), float(y)) for x, y in ring]
    walls = None
    if not b.shell.reaches_box_edge:
        walls = shell.offset_inward_mitre(roof, overhang_m) or shell.offset_inward_raster(
            roof, overhang_m
        )
    gutter = eave_main = None
    if b.planes:
        edges = shell._classify_edges(roof, b.roof_xyz, b.plane_of, b.planes, b.ground)
        gutter = sum(e.length_m for e in edges if e.kind == "eave")
        eave_main = shell.main_eave(edges)
    eave = b.shell.eave_m
    wall_h = eave_main if eave_main is not None else eave
    per = shell.ring_perimeter(walls) if walls is not None else None
    return {
        "roof_plan_drawn_m2": ol.signed_area(roof),
        "roof_perimeter_m": shell.ring_perimeter(roof),
        "perimeter_m": per,
        "footprint_m2": shell.ring_area(walls) if walls is not None else None,
        "long_side_m": shell.long_side(walls) if walls is not None else None,
        "gutter_m": gutter,
        "eave_main_m": eave_main,
        "wall_face_m2": per * wall_h if per is not None and wall_h is not None else None,
    }


def check_downstream(b: Building) -> bool:
    """Whether :func:`downstream` on today's outline gives derive's own numbers (exact)."""
    got = downstream(b, b.shell.roof_outline_m)
    s = b.shell
    return (
        got["perimeter_m"] == s.perimeter_m
        and got["gutter_m"] == s.gutter_m
        and got["eave_main_m"] == s.eave_main_m
        and got["wall_face_m2"] == s.wall_face_m2
        and got["footprint_m2"] == s.footprint_m2
    )


# ------------------------------------------------------------------ the truth sets


def local_ring(ring: Sequence[Sequence[float]], lon: float, lat: float) -> Ring:
    """A lon/lat ring in ground metres east and north of (lon, lat), by the shell's own mapping
    (Mercator metres x cos(lat))."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    out = []
    for x, y in ring:
        mx, my = to_mercator(float(x), float(y))
        out.append(((mx - cx) * k, (my - cy) * k))
    if len(out) > 1 and out[0] == out[-1]:
        out = out[:-1]
    return ol.ccw(out)


@dataclass
class Case:
    """One building of a truth set, its candidates' rings and scores."""

    set: str
    id: str
    meta: dict[str, Any]
    rings: dict[str, tuple[Ring, float, bool]] = field(default_factory=dict)
    scores: dict[str, dict[str, float]] = field(default_factory=dict)
    downstream: dict[str, dict[str, float | None]] = field(default_factory=dict)
    truth: Ring = field(default_factory=list)


def union_ring(parts: Sequence[Sequence[tuple[float, float]]], cell: float = UNION_CELL_M) -> Ring:
    """The outer ring of the union of polygons that touch: their cells' centres tested inside
    any part on a ``cell`` raster, the largest connected part hole-filled and traced along the
    cell edges (:func:`basis.geo.lidar.trace_outline`), then Douglas-Peucker at three cells
    (7.5 cm: at one cell's diagonal a turned wall keeps a stair corner or two; at three an L
    turned 0 to 45 degrees keeps its 6 corners and stays within 4.3 cm of the polygon). The
    county draws one house as several polygons (one a roof section) sharing edges; this is the
    house the lidar sees."""
    from scipy import ndimage

    rings = [np.asarray(ol.ccw(r), dtype=np.float64) for r in parts]
    allp = np.vstack(rings)
    lo = allp.min(axis=0) - 2 * cell
    hi = allp.max(axis=0) + 2 * cell
    nx, ny = (np.ceil((hi - lo) / cell).astype(int)) + 1
    ii, jj = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
    centres = np.column_stack(
        [(ii.ravel() + 0.5) * cell + lo[0], (jj.ravel() + 0.5) * cell + lo[1]]
    )
    inside = np.zeros(len(centres), dtype=bool)
    for r in rings:
        inside |= points_in(centres, r)
    mask = inside.reshape(nx, ny)
    labels, count = ndimage.label(mask)
    if count == 0:
        return []
    sizes = ndimage.sum(mask, labels, range(1, count + 1))
    mask = ndimage.binary_fill_holes(labels == (int(np.argmax(sizes)) + 1))
    return ol.trace_cells(
        mask, west=float(lo[0]), south=float(lo[1]), cell=cell, tolerance=3 * cell
    )


def house_parts(rings: Sequence[Ring], seed: int, touch: float = CLUSTER_M) -> list[int]:
    """The seed outline and every outline joined to it through outlines that touch (a
    boundary within ``touch`` metres, or one inside another)."""
    arrays = [np.asarray(r, dtype=np.float64) for r in rings]
    samples = [sample_boundary(r, 0.1) for r in arrays]

    def near(i: int, j: int) -> bool:
        if float(distance_to(samples[i], arrays[j])[0].min()) <= touch:
            return True
        return bool(points_in(arrays[i][:1], arrays[j]).any())

    chosen = [seed]
    frontier = [seed]
    while frontier:
        i = frontier.pop()
        for j in range(len(rings)):
            if j not in chosen and near(i, j):
                chosen.append(j)
                frontier.append(j)
    return sorted(chosen)


def fairfax_cases(folder: Path, truth_dir: Path) -> tuple[list[Case], list[dict[str, Any]]]:
    """Every Fairfax parcel with cached points: the house (the county outline on the parcel and
    every outline joined to it, as one ring: :func:`house_parts`, :func:`union_ring`) and the
    candidates. A building is scored only when today's outline and the house correspond: each
    covers at least half the other (the ISPRS benchmark's 50 % overlap rule); otherwise the
    lidar drafted another building or the county has not drawn this one. The second list:
    parcels left out, and why."""
    cases: list[Case] = []
    left: list[dict[str, Any]] = []
    for parcel in st.load_all(truth_dir):
        sub = folder / parcel.id
        if not (sub / "points.npz").is_file():
            left.append({"id": parcel.id, "why": "no cached points"})
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        found = house_outline(parcel, sub)
        if found is None:
            left.append({"id": parcel.id, "why": "no county building outline on the parcel"})
            continue
        lon, lat = interior_point(found[1])
        x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
        x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
        points = measure_points.load_points(sub)
        b = rebuild(points, lon, lat, (x0, y0, x1, y1))
        if b is None:
            left.append({"id": parcel.id, "why": "the shell drafted no outline"})
            continue
        rings = [local_ring(r, lon, lat) for r in buildings_of(parcel, sub)]
        parts = house_parts(rings, found[0])
        truth = rings[found[0]] if len(parts) == 1 else union_ring([rings[k] for k in parts])
        today = list(b.shell.roof_outline_m)
        inter = intersection_area(today, truth)
        cover_truth = inter / ol.signed_area(truth)
        cover_today = inter / ol.signed_area(today)
        case_meta = {
            "project": meta.get("project"),
            "classification": b.classification,
            "density_roof_per_m2": b.density,
            "spacing_m": b.spacing,
            "reaches_box_edge": b.shell.reaches_box_edge,
            "shell_code": b.shell.code,
            "truth_parts": len(parts),
            "truth_area_m2": ol.signed_area(truth),
            "today_covers_truth": cover_truth,
            "truth_covers_today": cover_today,
            "rebuild_exact": check_rebuild(b),
            "truth_direction_deg": math.degrees(ol.dominant_direction(truth)),
            "direction_mbr_deg": math.degrees(direction_mbr(b)),
            "direction_lines_deg": math.degrees(direction_lines(b)),
            "direction_today_deg": math.degrees(direction_today(b)),
        }
        if cover_truth < 0.5 or cover_today < 0.5:
            left.append(
                {
                    "id": parcel.id,
                    "why": f"no correspondence: today's outline covers {cover_truth:.0%} of the "
                    f"county's house and the house {cover_today:.0%} of it",
                    "meta": case_meta,
                }
            )
            continue
        case = Case("fairfax", parcel.id, case_meta, truth=truth)
        case.rings = run_candidates(b)
        for cid, (ring, _, _) in case.rings.items():
            if len(ring) >= 3:
                case.scores[cid] = shape_metrics(ring, truth)
        cases.append(case)
    return cases, left


def habs_cases(folder: Path, truth_dir: Path) -> tuple[list[Case], list[dict[str, Any]]]:
    """Every HABS house with cached points the shell drafts."""
    cases: list[Case] = []
    left: list[dict[str, Any]] = []
    for house in mt.load_all(truth_dir):
        sub = folder / house.id
        if not (sub / "points.npz").is_file():
            left.append({"id": house.id, "why": "no cached points"})
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
        x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
        b = rebuild(
            measure_points.load_points(sub),
            house.location.lon,
            house.location.lat,
            (x0, y0, x1, y1),
        )
        if b is None:
            left.append({"id": house.id, "why": "the shell drafted no outline"})
            continue
        case = Case(
            "habs",
            house.id,
            {
                "project": meta.get("project"),
                "standing": house.standing.status,
                "classification": b.classification,
                "density_roof_per_m2": b.density,
                "spacing_m": b.spacing,
                "reaches_box_edge": b.shell.reaches_box_edge,
                "rebuild_exact": check_rebuild(b),
                "downstream_exact": check_downstream(b),
                "direction_mbr_deg": math.degrees(direction_mbr(b)),
                "direction_lines_deg": math.degrees(direction_lines(b)),
                "direction_today_deg": math.degrees(direction_today(b)),
                "truths": {k: v.value for k, v in mt.truths(house).items()},
            },
        )
        case.rings = run_candidates(b)
        for cid, (ring, _, _) in case.rings.items():
            if len(ring) >= 3:
                case.downstream[cid] = downstream(b, ring)
        cases.append(case)
    return cases, left


# ------------------------------------------------------------------ statistics


def t95(df: int) -> float:
    from scipy import stats

    return float(stats.t.ppf(0.975, df))


def paired(values_a: Sequence[float], values_b: Sequence[float]) -> dict[str, float]:
    """Mean of b - a with the half-width of its 95 % interval (Student's t)."""
    d = np.asarray(values_b, dtype=float) - np.asarray(values_a, dtype=float)
    n = len(d)
    sd = float(d.std(ddof=1)) if n > 1 else math.nan
    half = t95(n - 1) * sd / math.sqrt(n) if n > 1 else math.nan
    return {"n": n, "mean": float(d.mean()) if n else math.nan, "ci95": half}


SHAPE_KEYS: Final = (
    "iou",
    "dist_mean_m",
    "dist_p95_m",
    "hausdorff_m",
    "polis_m",
    "area_pct",
    "perimeter_pct",
    "corner_ratio",
    "centroid_east_m",
    "centroid_north_m",
)


def summarize_shapes(
    cases: Sequence[Case], candidates: Sequence[Candidate], *, baseline: str = "grid-0.5"
) -> list[dict[str, Any]]:
    """Per candidate, on the buildings every candidate scored: the table's columns and the
    paired differences against the baseline (IoU, mean boundary distance, absolute area
    error)."""
    ids = [c.id for c in candidates]
    common = [c for c in cases if all(i in c.scores for i in ids)]
    rows = []
    for cand in candidates:
        s = [c.scores[cand.id] for c in common]
        if not s:
            continue
        sec = [c.rings[cand.id][1] for c in common]
        iou_v = [x["iou"] for x in s]
        row: dict[str, Any] = {
            "candidate": cand.id,
            "name": cand.name,
            "diagnostic": cand.diagnostic,
            "n": len(s),
            "iou_mean": statistics.fmean(iou_v),
            "iou_median": statistics.median(iou_v),
            "iou_worst": min(iou_v),
            "iou_worst_id": common[int(np.argmin(iou_v))].id,
            "dist_mean_m": statistics.fmean(x["dist_mean_m"] for x in s),
            "dist_p95_m": statistics.fmean(x["dist_p95_m"] for x in s),
            "hausdorff_worst_m": max(x["hausdorff_m"] for x in s),
            "hausdorff_mean_m": statistics.fmean(x["hausdorff_m"] for x in s),
            "polis_m": statistics.fmean(x["polis_m"] for x in s),
            "area_signed_pct": statistics.fmean(x["area_pct"] for x in s),
            "area_abs_pct": statistics.fmean(abs(x["area_pct"]) for x in s),
            "perimeter_signed_pct": statistics.fmean(x["perimeter_pct"] for x in s),
            "perimeter_abs_pct": statistics.fmean(abs(x["perimeter_pct"]) for x in s),
            "corner_ratio_mean": statistics.fmean(x["corner_ratio"] for x in s),
            "corners_mean": statistics.fmean(x["corners"] for x in s),
            "truth_corners_mean": statistics.fmean(x["truth_corners"] for x in s),
            "centroid_east_median_m": statistics.median(x["centroid_east_m"] for x in s),
            "centroid_north_median_m": statistics.median(x["centroid_north_m"] for x in s),
            "cpu_s_mean": statistics.fmean(sec),
            "fallbacks": sum(1 for c in common if c.rings[cand.id][2]),
        }
        if cand.id != baseline:
            base = [c.scores[baseline] for c in common]
            row["vs_baseline"] = {
                "iou": paired([x["iou"] for x in base], iou_v),
                "dist_mean_m": paired(
                    [x["dist_mean_m"] for x in base], [x["dist_mean_m"] for x in s]
                ),
                "area_abs_pct": paired(
                    [abs(x["area_pct"]) for x in base], [abs(x["area_pct"]) for x in s]
                ),
            }
        rows.append(row)
    best = max((r for r in rows if not r["diagnostic"]), key=lambda r: r["iou_mean"])
    for row in rows:
        if row["candidate"] == best["candidate"]:
            continue
        a = [c.scores[best["candidate"]] for c in common]
        b = [c.scores[row["candidate"]] for c in common]
        row["vs_best"] = {
            "best": best["candidate"],
            "iou": paired([x["iou"] for x in a], [x["iou"] for x in b]),
            "dist_mean_m": paired([x["dist_mean_m"] for x in a], [x["dist_mean_m"] for x in b]),
        }
    return rows


def summarize_habs(
    cases: Sequence[Case], candidates: Sequence[Candidate], *, baseline: str = "grid-0.5"
) -> list[dict[str, Any]]:
    """Per candidate and quantity, signed and absolute % error against the drawings on the
    houses where the truth exists (``unchanged`` houses only, as EVAL_REPORT 105.1), and the
    paired difference of absolute errors against today's outline."""
    pairs = {
        "roof_plan_drawn_m2": ("roof_plan_sf", SQM_TO_SF),
        "perimeter_m": ("perimeter_ft", M_TO_FT),
        "long_side_m": ("long_side_ft", M_TO_FT),
        "wall_face_m2": ("wall_area_gross_sf", SQM_TO_SF),
        "gutter_m": ("gutter_ft", M_TO_FT),
    }
    keep = [c for c in cases if c.meta.get("standing") == "unchanged"]
    rows = []
    for cand in candidates:
        for qty, (truth_key, factor) in pairs.items():
            errs: list[tuple[str, float, float]] = []
            for c in keep:
                t = c.meta["truths"].get(truth_key)
                got = c.downstream.get(cand.id, {}).get(qty)
                base = c.downstream.get(baseline, {}).get(qty)
                if t is None or got is None or base is None:
                    continue
                errs.append((c.id, (got * factor - t) / t * 100.0, (base * factor - t) / t * 100.0))
            if not errs:
                continue
            row: dict[str, Any] = {
                "candidate": cand.id,
                "quantity": truth_key,
                "n": len(errs),
                "houses": [e[0] for e in errs],
                "signed_pct": statistics.fmean(e[1] for e in errs),
                "abs_pct": statistics.fmean(abs(e[1]) for e in errs),
                "worst_abs_pct": max(abs(e[1]) for e in errs),
                "per_house_pct": {e[0]: e[1] for e in errs},
                "baseline_abs_pct": statistics.fmean(abs(e[2]) for e in errs),
            }
            if cand.id != baseline:
                row["vs_baseline_abs"] = paired(
                    [abs(e[2]) for e in errs], [abs(e[1]) for e in errs]
                )
            rows.append(row)
    return rows


def direction_errors(cases: Sequence[Case]) -> list[dict[str, Any]]:
    """Per direction estimate: its error against the county outline's own direction
    (:func:`basis.geo.outline.dominant_direction` of the true ring), in degrees mod 90."""
    rows = []
    for key, name in (
        ("direction_mbr_deg", "minimum-area rectangle of the roof points"),
        ("direction_lines_deg", "lines fitted to the alpha shape's boundary (used for squaring)"),
        ("direction_today_deg", "today's outline's edges"),
    ):
        err = [
            abs((c.meta[key] - c.meta["truth_direction_deg"] + 45.0) % 90.0 - 45.0) for c in cases
        ]
        if not err:
            continue
        rows.append(
            {
                "estimate": key,
                "name": name,
                "n": len(err),
                "mean_deg": statistics.fmean(err),
                "median_deg": statistics.median(err),
                "worst_deg": max(err),
                "within_2_deg": sum(1 for e in err if e <= 2.0),
            }
        )
    return rows


# ------------------------------------------------------------------ rendering


def render_directions(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "## The building's direction against the county outline's",
        "",
        "| Estimate | n | Mean error (deg) | Median | Worst | Within 2 deg |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['name']} | {r['n']} | {_f(r['mean_deg'], 1)} | {_f(r['median_deg'], 1)} | "
            f"{_f(r['worst_deg'], 1)} | {r['within_2_deg']} |"
        )
    return "\n".join(lines) + "\n"


def _f(v: Any, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return ""
    return f"{v:.{digits}f}"


def _pm(d: Mapping[str, float] | None, digits: int = 3) -> str:
    if not d:
        return ""
    return f"{d['mean']:+.{digits}f} (+-{d['ci95']:.{digits}f})"


def render_shapes(rows: Sequence[Mapping[str, Any]], title: str) -> str:
    lines = [
        f"## {title}",
        "",
        "| Candidate | n | IoU mean / median / worst | Boundary dist mean / p95 (m) | "
        "Hausdorff mean / worst (m) | PoLiS (m) | Area signed / abs % | "
        "Perimeter signed / abs % | Corners / truth (ratio) | Centroid E / N median (m) | "
        "CPU s | IoU diff vs today (95 %) | Dist diff vs today (95 %) | "
        "IoU diff vs best (95 %) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        vb = r.get("vs_baseline") or {}
        vbest = r.get("vs_best") or {}
        lines.append(
            "| "
            + " | ".join(
                [
                    f"{r['candidate']}{' (diag.)' if r['diagnostic'] else ''}",
                    str(r["n"]),
                    f"{_f(r['iou_mean'], 3)} / {_f(r['iou_median'], 3)} / "
                    f"{_f(r['iou_worst'], 3)} ({r['iou_worst_id']})",
                    f"{_f(r['dist_mean_m'])} / {_f(r['dist_p95_m'])}",
                    f"{_f(r['hausdorff_mean_m'])} / {_f(r['hausdorff_worst_m'])}",
                    _f(r["polis_m"]),
                    f"{_f(r['area_signed_pct'], 1)} / {_f(r['area_abs_pct'], 1)}",
                    f"{_f(r['perimeter_signed_pct'], 1)} / {_f(r['perimeter_abs_pct'], 1)}",
                    f"{_f(r['corners_mean'], 1)} / {_f(r['truth_corners_mean'], 1)} "
                    f"({_f(r['corner_ratio_mean'])})",
                    f"{_f(r['centroid_east_median_m'])} / {_f(r['centroid_north_median_m'])}",
                    f"{r['cpu_s_mean']:.4f}"
                    + (f" ({r['fallbacks']} fallback)" if r["fallbacks"] else ""),
                    _pm(vb.get("iou")),
                    _pm(vb.get("dist_mean_m")),
                    _pm(vbest.get("iou")),
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def render_habs(rows: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        "## HABS houses standing unchanged: the section-105 quantities on each candidate outline",
        "",
        "| Candidate | Quantity | n | Signed % | Abs % | Worst abs % | Today abs % | Abs diff vs "
        "today (95 %) | Per house signed % |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['candidate']} | {r['quantity']} | {r['n']} | {_f(r['signed_pct'], 1)} | "
            f"{_f(r['abs_pct'], 1)} | {_f(r['worst_abs_pct'], 1)} | "
            f"{_f(r['baseline_abs_pct'], 1)} | {_pm(r.get('vs_baseline_abs'), 1)} | "
            + ", ".join(f"{k} {v:+.1f}" for k, v in r["per_house_pct"].items())
            + " |"
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ main


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.outline_eval", description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fairfax", type=Path, help="the cached points per Fairfax parcel")
    parser.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    parser.add_argument("--habs", type=Path, help="the cached points per HABS house")
    parser.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    parser.add_argument(
        "--shift",
        action="store_true",
        help="also score Fairfax with the candidates moved by the median centroid offset of "
        "today's outline (one shift for the whole set: a registration check, not a method)",
    )
    return parser.parse_args(argv)


def _case_json(c: Case) -> dict[str, Any]:
    return {
        "set": c.set,
        "id": c.id,
        "meta": c.meta,
        "truth": c.truth,
        "rings": {k: {"ring": r, "cpu_s": s, "fell_back": f} for k, (r, s, f) in c.rings.items()},
        "scores": c.scores,
        "downstream": c.downstream,
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    try:
        text = "# Roof outline harness\n\n"
        result: dict[str, Any] = {"candidates": [asdict_candidate(c) for c in CANDIDATES]}
        all_cases: list[Case] = []
        if args.fairfax is not None:
            run.input("fairfax_points", args.fairfax)
            for p in sorted(args.fairfax_truth.glob("*.json")):
                run.dataset(p, name=f"site_truth/{p.stem}")
            cases, left = fairfax_cases(args.fairfax, args.fairfax_truth)
            all_cases += cases
            rows = summarize_shapes(cases, CANDIDATES)
            text += render_shapes(rows, f"Fairfax county roof outlines ({len(cases)} buildings)")
            result["fairfax"] = {"rows": rows, "left_out": left}
            directions = direction_errors(cases)
            text += "\n" + render_directions(directions)
            result["fairfax_directions"] = directions
            single = [c for c in cases if c.meta["truth_parts"] == 1]
            if len(single) != len(cases):
                rows_one = summarize_shapes(single, CANDIDATES)
                text += "\n" + render_shapes(
                    rows_one,
                    f"Fairfax, houses the county drew as one outline ({len(single)}; the exact "
                    "polygon, no raster union)",
                )
                result["fairfax_one_part"] = rows_one
            if args.shift and cases:
                de = statistics.median(c.scores["grid-0.5"]["centroid_east_m"] for c in cases)
                dn = statistics.median(c.scores["grid-0.5"]["centroid_north_m"] for c in cases)
                moved: list[Case] = []
                for c in cases:
                    m = Case(c.set, c.id, c.meta, c.rings, {}, {}, c.truth)
                    for cid, (ring, _, _) in c.rings.items():
                        if len(ring) >= 3:
                            m.scores[cid] = shape_metrics(shifted(ring, -de, -dn), c.truth)
                    moved.append(m)
                rows_shift = summarize_shapes(moved, CANDIDATES)
                text += "\n" + render_shapes(
                    rows_shift,
                    f"Fairfax, every candidate moved by ({-de:+.2f}, {-dn:+.2f}) m "
                    "(the median offset of today's outline; registration check)",
                )
                result["fairfax_shifted"] = {"shift_m": [-de, -dn], "rows": rows_shift}
            for c in cases:
                run.case(
                    f"fairfax/{c.id}/rebuild_exact",
                    "passed" if c.meta["rebuild_exact"] else "failed",
                    detail={"project": c.meta["project"]},
                )
            text += (
                "\nLeft out: "
                + (", ".join(f"{x['id']} ({x['why']})" for x in left) or "none")
                + "\n"
            )
        if args.habs is not None:
            run.input("habs_points", args.habs)
            for p in sorted(args.habs_truth.glob("*.json")):
                run.dataset(p, name=f"measure_truth/{p.stem}")
            cases, left = habs_cases(args.habs, args.habs_truth)
            all_cases += cases
            rows_h = summarize_habs(cases, CANDIDATES)
            text += "\n" + render_habs(rows_h)
            text += (
                "\nLeft out: "
                + (", ".join(f"{x['id']} ({x['why']})" for x in left) or "none")
                + "\n"
            )
            result["habs"] = {"rows": rows_h, "left_out": left}
            for c in cases:
                ok = c.meta["rebuild_exact"] and c.meta["downstream_exact"]
                run.case(
                    f"habs/{c.id}/rebuild_exact",
                    "passed" if ok else "failed",
                    detail={
                        "rebuild": c.meta["rebuild_exact"],
                        "downstream": c.meta["downstream_exact"],
                    },
                )
        result["cases"] = [_case_json(c) for c in all_cases]
        (args.out / "outline_eval.md").write_text(text, encoding="utf-8")
        (args.out / "outline_eval.json").write_text(
            json.dumps(result, indent=1, default=float) + "\n", encoding="utf-8"
        )
        print(text)
        run.finish(
            {
                "fairfax_buildings": len([c for c in all_cases if c.set == "fairfax"]),
                "habs_houses": len([c for c in all_cases if c.set == "habs"]),
                "candidates": [c.id for c in CANDIDATES],
                "cost_usd": 0.0,
            }
        )
    except (ValueError, OSError, ArithmeticError, LookupError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        run.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        return 2
    return 0 if all(c["outcome"] == "passed" for c in run.cases) else 1


def asdict_candidate(c: Candidate) -> dict[str, Any]:
    return {"id": c.id, "name": c.name, "diagnostic": c.diagnostic}


__all__ = [
    "CANDIDATES",
    "Building",
    "Candidate",
    "Case",
    "centroid",
    "corners",
    "downstream",
    "intersection_area",
    "iou",
    "local_ring",
    "main",
    "paired",
    "rebuild",
    "sample_boundary",
    "shape_metrics",
]

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
