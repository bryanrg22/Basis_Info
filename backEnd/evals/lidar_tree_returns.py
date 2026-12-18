"""``python -m evals.lidar_tree_returns``: the lidar's own returns over the drafted roof, as a
check for drafts that run into trees or yards and for roof the draft leaves under a tree
(EVAL_REPORT 190). Free and offline: the coverage houses' stored points, no call of any kind.

Section 189 found that the noise left in the overhead strip checks is tree cover: fitting
drafts that run under tree crowns are flagged, and the wrong drafts are lobes into trees
(h090, h120), a strip over a side yard (h171) and a draft that is too small under trees (h188).
The points the gather drafts from say more than a picture does about trees: each carries its
return number and number of returns (a pulse that comes back several times went through
leaves), some projects classify vegetation (ASPRS 3 to 5) and buildings (6), and a roof is a
plane while a crown is rough. This harness measures, per drafted roof:

* **(a)** the share of the draft's cells holding a vegetation-classed point or an earlier
  return of a multi-return pulse above 2 m (only where the project records them);
* **(b)** the share of the draft's cells where the elevated last returns are not planar (the
  lasclassify roughness test on the last returns), or lie off the roof planes fitted to the
  draft's own points;
* **(e)** the share of the draft's cells where the laser reached the ground (a roof stops the
  pulse; the ground mask of Awrangjeb and Fraser), and the share with no roof surface at all;
* **(d)** roof just outside the draft under canopy: planar elevated last returns under an
  earlier return, joined to the draft through roof cells (h188's kind);
* **(c)** (``redraft``) the draft made again from the points with vegetation-classed points and
  the earlier returns of multi-return pulses dropped, and its area compared;

and their combinations. ``research.md`` (private) holds the standard and the rule, written
before the full score. Stages:

* ``score``: every drafted coverage house's measures, and those of section 171's planted
  mistakes and of planted tree lobes (the draft joined to the real canopy beside it).
* ``choose``: on the development houses only, the lines that flag at most 1 in 20 fitting
  drafts; the most planted strips and tree lobes caught, then thirds, then the higher lines.
* ``heldout``: the held-out houses scored once with the frozen choice (refuses a second run).
* ``fairfax``: the same measures on the 33 Fairfax laser drafts against their surveyed roofs.
* ``redraft``: (c) on every coverage house and on Fairfax, with the area against the survey.
* ``draw`` / ``founder``: pictures (private).

Private homes: every file goes under the private data directory. Usage (from ``backEnd/``)::

    uv run python -m evals.lidar_tree_returns score --out OUT/score
    uv run python -m evals.lidar_tree_returns choose --score OUT/score
    uv run python -m evals.lidar_tree_returns heldout --score OUT/score
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.geo import lidar, shell
from basis.geo.geometry import from_mercator, to_mercator
from evals import combine_sources as cs
from evals import lidar_coverage as lc
from evals import record

COMPONENT: Final = "lidar_tree_returns"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
ROOT: Final = DATA / "verification" / COMPONENT / VERSION
#: Section 188's table of drafted coverage houses: pin, drafted roof, reading, split.
PICTURES: Final = DATA / "verification" / "sam3_strip_check" / "v1" / "pictures.json"
#: The other checks' rows on the same houses, for the side-by-side table.
SAM3_SCORE: Final = DATA / "verification" / "sam3_strip_check" / "v1" / "score_full" / "score.json"
TWO_SIDED_ROWS: Final = DATA / "verification" / "sam3_two_sided" / "v1" / "score" / "rows.json"
OVERHEAD_SCORE: Final = DATA / "verification" / "overhead_check" / "v1" / "run1" / "score.json"
EARTH_STRIP: Final = (
    DATA
    / "verification"
    / "earth_heldout"
    / "v1"
    / "run_2026-12-17"
    / "strip"
    / "earth_strip_check.json"
)
#: Section 173's wrong set (the author's look): every wrong draft of both splits.
WRONG_ALL: Final = ("h019", "h090", "h096", "h120", "h171", "h184", "h188")

#: The cell the measures are read on (m): about two points a square metre on most projects.
CELL_M: Final = 1.0
#: How far around the draft the points are read (m): (d) looks this far out.
MARGIN_M: Final = 8.0
#: Above the ground: a point this high is elevated (lasclassify's ``-ground_offset 2``); below
#: :data:`GROUND_HIT_M` the pulse reached the ground.
ELEVATED_M: Final = 2.0
GROUND_HIT_M: Final = 1.0
#: The shell's own planarity (lasclassify ``-planar 0.1``; :mod:`basis.geo.shell`).
PLANAR_STD_M: Final = shell.PLANAR_STD_M
PLANAR_REACH_M: Final = shell.PLANAR_REACH_M
#: A cell is rough or off the planes when under this share of its elevated last returns are
#: planar or on a plane.
CELL_SHARE: Final = 0.5
#: A roof plane is one of the main planes when it holds at least this share of the draft's
#: elevated last returns (and the shell's 12 points).
MAIN_PLANE_SHARE: Final = 0.03
#: The opening that takes the draft's 1 m edge band out of the shares (cells): an eave's edge
#: returns two pulses and the grid outline runs up to a cell past the roof.
OPENING_CELLS: Final = 1
#: (d): roof outside the draft counts within this distance of it (m).
HIDDEN_REACH_M: Final = 6.0
#: Planted tree lobes: canopy within this distance of the draft joins it, if at least this much.
LOBE_REACH_M: Final = 5.0
LOBE_MIN_M2: Final = 10.0
LOBE_TOUCH_M: Final = 1.0
VEG_CLASSES: Final = (3, 4, 5)
#: The first-minus-last return difference that marks a pulse that went through a crown (m).
FIRST_LAST_M: Final = 1.0

#: The flag lines swept for a share (the draft's area flagged over it).
LINES: Final = (0.02, 0.04, 0.06, 0.08, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30, 0.40)
#: The lines swept for (d) when combined (None: that side off).
HIDDEN_LINES: Final[tuple[float | None, ...]] = (0.05, 0.10, 0.15, 0.20, 0.30, 0.40, None)
NOISE_LIMIT: Final = 0.05

#: The single measures (id, what it is). Each flags a draft when its share is over the line.
MEASURES: Final = {
    "a_veg": "cells with an elevated vegetation-classed point, ASPRS 3 to 5 (opened)",
    "a_multi": "cells with an elevated earlier return 1 m over the lowest last return (opened)",
    "a_either": "cells with either (opened)",
    "b_rough": "cells whose elevated last returns are mostly not planar (opened)",
    "b_offplane": "cells whose elevated last returns are mostly off the main roof planes (opened)",
    "e_ground": "cells whose last returns mostly reached the ground (opened)",
    "e_open": "cells with no planar elevated last return: no roof surface seen (opened)",
    "d_hidden": "roof under canopy just outside the draft, joined to it, over the draft's area",
    "d_roof_out": "any roof just outside the draft joined to it, over the draft's area",
    "d_coplanar": "d_hidden's roof only on the draft's own planes (after the held-out score)",
}
#: The first side of a combination (each with or without (d)).
FIRST_SIDES: Final = ("a_veg", "a_multi", "a_either", "b_rough", "b_offplane", "e_ground", "e_open")

Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ the measures (pure)


@dataclass(frozen=True, slots=True)
class Frame:
    """The points around a draft in ground metres east and north of the pin (on the pin's
    datum: the gather's shift applied), with each point's height above the ground."""

    e: NDArray[np.float64]
    n: NDArray[np.float64]
    z: NDArray[np.float64]
    hag: NDArray[np.float64]
    cls: NDArray[np.int64]
    rn: NDArray[np.int64]
    nr: NDArray[np.int64]
    west: float
    south: float
    nx: int
    ny: int


def ring_m(ring_lonlat: Sequence[Sequence[float]], lon: float, lat: float) -> Ring:
    """A lon/lat ring (WGS 84) in ground metres east and north of the pin."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    out = []
    for c in ring_lonlat:
        x, y = to_mercator(float(c[0]), float(c[1]))
        out.append(((x - cx) * k, (y - cy) * k))
    return out


def ring_lonlat(ring: Sequence[tuple[float, float]], lon: float, lat: float) -> list[list[float]]:
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    return [list(from_mercator(cx + e / k, cy + n / k)) for e, n in ring]


def frame_of(
    points: shell.ShellPoints,
    ring: Sequence[tuple[float, float]],
    lon: float,
    lat: float,
    shift_m: tuple[float, float],
    margin_m: float = MARGIN_M,
) -> Frame | None:
    """The points within ``margin_m`` of the ring's box, placed as the gather placed them
    (``shift_m``: the datum move, east and north), with their height above a ground surface
    made from the project's ground class (:func:`basis.geo.shell.ground_surface`). None with
    no ground point to measure from."""
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    e = (points.x + shift_m[0] / k - cx) * k
    n = (points.y + shift_m[1] / k - cy) * k
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    west = math.floor(min(xs) - margin_m)
    south = math.floor(min(ys) - margin_m)
    east_edge = math.ceil(max(xs) + margin_m)
    north_edge = math.ceil(max(ys) + margin_m)
    sel = (e >= west) & (e < east_edge) & (n >= south) & (n < north_edge)
    if not sel.any():
        return None
    nx = max(1, int(round((east_edge - west) / CELL_M)))
    ny = max(1, int(round((north_edge - south) / CELL_M)))
    e, n, z = e[sel], n[sel], points.z[sel]
    cls = points.cls[sel]
    g = cls == lidar.GROUND
    if not g.any():
        return None
    gx = max(1, math.ceil((east_edge - west) / shell.GROUND_CELL_M))
    gy = max(1, math.ceil((north_edge - south) / shell.GROUND_CELL_M))
    surface = shell.ground_surface(e[g], n[g], z[g], west, south, gx, gy)
    gi = np.clip(((e - west) / shell.GROUND_CELL_M).astype(np.int64), 0, gx - 1)
    gj = np.clip(((n - south) / shell.GROUND_CELL_M).astype(np.int64), 0, gy - 1)
    hag = z - surface[gi, gj]
    return Frame(
        e,
        n,
        z,
        hag,
        cls,
        points.return_number[sel],
        points.number_of_returns[sel],
        float(west),
        float(south),
        nx,
        ny,
    )


def cells_in(ring: Sequence[tuple[float, float]], f: Frame) -> NDArray[np.bool_]:
    """The frame's cells whose centre lies inside the ring."""
    xs = f.west + (np.arange(f.nx) + 0.5) * CELL_M
    ys = f.south + (np.arange(f.ny) + 0.5) * CELL_M
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    hit = shell.points_in_ring(np.column_stack([gx.ravel(), gy.ravel()]), np.asarray(ring))
    return np.asarray(hit.reshape(f.nx, f.ny), dtype=bool)


@dataclass(frozen=True, slots=True)
class Returns:
    """Per point and per cell what the returns say (:func:`returns_of`)."""

    ci: NDArray[np.int64]
    cj: NDArray[np.int64]
    last: NDArray[np.bool_]  # the last (or only) return of its pulse
    earlier: NDArray[np.bool_]  # an earlier return of a pulse that came back several times
    elevated: NDArray[np.bool_]
    ground_hit: NDArray[np.bool_]
    veg: NDArray[np.bool_]
    planar: NDArray[np.bool_]  # an elevated last return whose 10 neighbours are a plane
    has_veg_classes: bool
    has_multi: bool

    def count(self, which: NDArray[np.bool_], nx: int, ny: int) -> NDArray[np.int64]:
        flat = self.ci[which] * ny + self.cj[which]
        return np.bincount(flat, minlength=nx * ny).reshape(nx, ny)


def returns_of(f: Frame) -> Returns:
    """Each point's return kind, height class and planarity. A pulse with a number of returns
    of 0 or 1 is a single return. Planarity is the shell's own test (the plane through a
    point's ``PLANAR_K`` nearest neighbours: within ``PLANAR_STD_M``, reaching no farther than
    ``PLANAR_REACH_M``, not steeper than ``MAX_ROOF_SLOPE_DEG``), on the elevated last returns
    only: under a crown the roof is the last return, and a crown's last returns are branches or
    the ground."""
    single = f.nr <= 1
    last = single | (f.rn >= f.nr)
    earlier = ~single & (f.rn < f.nr)
    elevated = f.hag >= ELEVATED_M
    ground_hit = f.hag < GROUND_HIT_M
    veg = np.isin(f.cls, VEG_CLASSES)
    planar = np.zeros(len(f.e), dtype=bool)
    idx = np.nonzero(last & elevated)[0]
    if idx.size >= 3:
        normal, std, reach = shell.local_normals(f.e[idx], f.n[idx], f.z[idx])
        slope = np.degrees(np.arccos(np.clip(normal[:, 2], -1.0, 1.0)))
        ok = (std <= PLANAR_STD_M) & (reach <= PLANAR_REACH_M) & (slope <= shell.MAX_ROOF_SLOPE_DEG)
        planar[idx[ok]] = True
    ci = np.clip(((f.e - f.west) / CELL_M).astype(np.int64), 0, f.nx - 1)
    cj = np.clip(((f.n - f.south) / CELL_M).astype(np.int64), 0, f.ny - 1)
    return Returns(
        ci,
        cj,
        last,
        earlier,
        elevated,
        ground_hit,
        veg,
        planar,
        bool(veg.any()),
        bool(earlier.any()),
    )


def first_last(f: Frame, r: Returns) -> NDArray[np.bool_]:
    """The cells where an elevated earlier return of a multi-return pulse stands at least
    :data:`FIRST_LAST_M` above the cell's lowest last return (the first-minus-last pulse test
    of the building-extraction literature: a gently sloped roof stays under it, a crown that the
    pulse went through does not)."""
    low = np.full((f.nx, f.ny), np.inf)
    sel = np.nonzero(r.last)[0]
    np.minimum.at(low, (r.ci[sel], r.cj[sel]), f.z[sel])
    up = np.nonzero(r.earlier & r.elevated)[0]
    hit = f.z[up] >= low[r.ci[up], r.cj[up]] + FIRST_LAST_M
    out = np.zeros((f.nx, f.ny), dtype=bool)
    out[r.ci[up[hit]], r.cj[up[hit]]] = True
    return out


def trees_over(f: Frame, r: Returns) -> NDArray[np.bool_]:
    """The cells where a tree stands over a roof: an elevated earlier return (or an elevated
    vegetation-classed point) at least :data:`FIRST_LAST_M` above the cell's highest planar
    elevated last return. An eave's two returns (the eave, then the ground) do not count: the
    first is not above the roof."""
    top = np.full((f.nx, f.ny), -np.inf)
    sel = np.nonzero(r.planar)[0]
    np.maximum.at(top, (r.ci[sel], r.cj[sel]), f.z[sel])
    up = np.nonzero((r.earlier | r.veg) & r.elevated)[0]
    hit = f.z[up] >= top[r.ci[up], r.cj[up]] + FIRST_LAST_M
    out = np.zeros((f.nx, f.ny), dtype=bool)
    out[r.ci[up[hit]], r.cj[up[hit]]] = True
    return out & np.isfinite(top)


def _cross() -> NDArray[np.bool_]:
    from scipy import ndimage

    return np.asarray(ndimage.generate_binary_structure(2, 1), dtype=bool)


def opened(cells: NDArray[np.bool_], within: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """``cells`` inside ``within`` less the thin parts: an opening by a cross of
    :data:`OPENING_CELLS` (the draft's edge band of one cell goes, a lobe or strip stays)."""
    from scipy import ndimage

    got = cells & within
    if OPENING_CELLS <= 0 or not got.any():
        return got
    return np.asarray(
        ndimage.binary_opening(got, structure=_cross(), iterations=OPENING_CELLS), dtype=bool
    )


def main_planes(f: Frame, r: Returns, draft: NDArray[np.bool_]) -> tuple[NDArray[np.bool_], int]:
    """Which elevated last returns lie on one of the main roof planes fitted to the draft's
    own elevated last returns (the shell's RANSAC, :func:`basis.geo.shell.fit_planes`; a main
    plane holds :data:`MAIN_PLANE_SHARE` of them), and how many main planes there are. Every
    elevated last return in the frame is tested against the plane of the draft cell nearest it."""
    from scipy import ndimage

    on = np.zeros(len(f.e), dtype=bool)
    inside = r.last & r.elevated & draft[r.ci, r.cj]
    idx = np.nonzero(inside)[0]
    if idx.size < shell.MIN_PLANE_POINTS:
        return on, 0
    pts = np.column_stack([f.e[idx], f.n[idx], f.z[idx]])
    normals, _, _ = shell.local_normals(pts[:, 0], pts[:, 1], pts[:, 2])
    planes, label = shell.fit_planes(pts, normals)
    least = max(shell.MIN_PLANE_POINTS, int(math.ceil(MAIN_PLANE_SHARE * idx.size)))
    keep = [q for q in range(len(planes)) if int((label == q).sum()) >= least]
    if not keep:
        return on, 0
    # Each draft cell takes the main plane most of its points belong to; others the nearest.
    votes = np.full((f.nx, f.ny, len(keep)), 0, dtype=np.int64)
    for slot, q in enumerate(keep):
        sel = idx[label == q]
        np.add.at(votes[:, :, slot], (r.ci[sel], r.cj[sel]), 1)
    has = votes.sum(axis=2) > 0
    cell_plane = np.where(has, votes.argmax(axis=2), -1)
    _, (ii, jj) = ndimage.distance_transform_edt(~has, return_indices=True)
    test = np.nonzero(r.last & r.elevated)[0]
    slot = cell_plane[ii[r.ci[test], r.cj[test]], jj[r.ci[test], r.cj[test]]]
    nrm = np.array([planes[keep[int(s)]][0] for s in slot])
    off = np.array([planes[keep[int(s)]][1] for s in slot])
    p3 = np.column_stack([f.e[test], f.n[test], f.z[test]])
    on[test[np.abs((p3 * nrm).sum(axis=1) - off) <= shell.PLANE_DISTANCE_M]] = True
    return on, len(keep)


def tree_measures(
    points: shell.ShellPoints,
    roof_lonlat: Sequence[Sequence[float]],
    lon: float,
    lat: float,
    shift_m: tuple[float, float],
) -> dict[str, Any] | None:
    """Every measure of :data:`MEASURES` for a drafted roof (``roof_lonlat``: the gather's roof
    outline on WGS 84; ``shift_m``: the gather's datum move), with the counts behind them and
    the seconds taken. A share is None where the project records nothing to read it from (no
    vegetation classes, no multi-return pulses). None with no ground class or no point under
    the draft."""
    from scipy import ndimage

    t0 = time.perf_counter()
    ring = ring_m(roof_lonlat, lon, lat)
    f = frame_of(points, ring, lon, lat, shift_m)
    if f is None:
        return None
    draft = cells_in(ring, f)
    r = returns_of(f)
    nx, ny = f.nx, f.ny
    any_pt = r.count(np.ones(len(f.e), dtype=bool), nx, ny) > 0
    n_last = r.count(r.last, nx, ny)
    n_elev_last = r.count(r.last & r.elevated, nx, ny)
    n_planar = r.count(r.planar, nx, ny)
    n_ground = r.count(r.last & r.ground_hit, nx, ny)
    canopy = first_last(f, r)
    vegc = r.count(r.veg & r.elevated, nx, ny) > 0
    seen = draft & any_pt
    n_seen = int(seen.sum())
    if n_seen == 0:
        return None
    on_plane, n_planes = main_planes(f, r, draft)
    n_on = r.count(on_plane, nx, ny)
    rough = (n_elev_last > 0) & (n_planar < CELL_SHARE * n_elev_last)
    offplane = (n_elev_last > 0) & (n_on < CELL_SHARE * n_elev_last)
    ground = (n_last > 0) & (n_ground > CELL_SHARE * n_last)
    no_roof = (n_last > 0) & (n_planar == 0)
    over = trees_over(f, r)

    def share(cells: NDArray[np.bool_]) -> float:
        return round(float((cells & seen).sum()) / n_seen, 4)

    # (d): roof cells outside the draft, joined to it through roof cells or cells with no
    # return (never across a ground or tree cell), within the reach; under trees for d_hidden.
    roof_cells = n_planar > 0
    empty = ~any_pt
    reach = ndimage.distance_transform_edt(~draft) * CELL_M <= HIDDEN_REACH_M
    passable = (roof_cells | empty | draft) & reach
    lab, _ = ndimage.label(passable, structure=np.ones((3, 3), bool))
    touching = sorted(set(np.unique(lab[draft]).tolist()) - {0})
    joined = np.isin(lab, touching) & ~draft & roof_cells
    draft_m2 = float(draft.sum()) * CELL_M * CELL_M
    under = joined & over
    # After the held-out score (190.6): only the hidden roof that continues the draft's own
    # roof (most of the cell's planar last returns on the plane of the nearest draft cell's main
    # plane, the shell's grow test), not a crown's flat layer or a lower roof under trees.
    coplanar = (
        under & (n_planar > 0) & (r.count(on_plane & r.planar, nx, ny) >= CELL_SHARE * n_planar)
    )
    out = {
        "a_veg": share(opened(vegc, seen)) if r.has_veg_classes else None,
        "a_multi": share(opened(canopy, seen)) if r.has_multi else None,
        "a_either": share(opened(vegc | canopy, seen))
        if (r.has_veg_classes or r.has_multi)
        else None,
        "b_rough": share(opened(rough, seen)),
        "b_offplane": share(opened(offplane, seen)) if n_planes else None,
        "e_ground": share(opened(ground, seen)),
        "e_open": share(opened(no_roof, seen)),
        "d_hidden": round(float(under.sum()) * CELL_M * CELL_M / draft_m2, 4),
        "d_roof_out": round(float(joined.sum()) * CELL_M * CELL_M / draft_m2, 4),
        "d_coplanar": round(float(coplanar.sum()) * CELL_M * CELL_M / draft_m2, 4),
        "cells_seen": n_seen,
        "draft_m2": round(draft_m2, 1),
        "main_planes": n_planes,
        "has_veg_classes": r.has_veg_classes,
        "has_multi": r.has_multi,
        "points": int(len(f.e)),
    }
    out["seconds"] = round(time.perf_counter() - t0, 4)
    return out


def flagged(
    m: Mapping[str, Any] | None,
    first: str,
    line: float,
    hidden: float | None,
    second: str = "d_hidden",
) -> bool | None:
    """A rule's verdict: ``first`` over ``line``, or the other side ``second`` (``d_hidden``,
    or after the held-out score ``d_coplanar``) over ``hidden`` (None: off). None when nothing
    could be read (no measure, or ``first`` not readable on this project)."""
    if m is None:
        return None
    v = m.get(first)
    if v is None:
        return None
    return bool(v > line) or (hidden is not None and bool(m[second] > hidden))


# ------------------------------------------------------------------ planted tree lobes


def planted_lobe(
    points: shell.ShellPoints,
    roof_lonlat: Sequence[Sequence[float]],
    lon: float,
    lat: float,
    shift_m: tuple[float, float],
) -> tuple[list[list[float]] | None, str]:
    """The draft joined to the real canopy beside it, or None and why. Canopy is read from
    the project's own labels and returns only (an elevated vegetation-classed point, or an
    elevated earlier return of a multi-return pulse; never a building-classed cell), not from
    the measures' planarity: the canopy within :data:`LOBE_TOUCH_M` of the draft, cut to
    :data:`LOBE_REACH_M` from it, its largest piece of at least :data:`LOBE_MIN_M2`."""
    from scipy import ndimage

    ring = ring_m(roof_lonlat, lon, lat)
    f = frame_of(points, ring, lon, lat, shift_m)
    if f is None:
        return None, "no ground class"
    r = returns_of(f)
    if not (r.has_multi or r.has_veg_classes):
        return None, "the project records neither multi-return pulses nor vegetation classes"
    draft = cells_in(ring, f)
    nx, ny = f.nx, f.ny
    canopy = r.count((r.earlier | r.veg) & r.elevated, nx, ny) > 0
    building = r.count(f.cls == lidar.BUILDING, nx, ny) > 0
    canopy &= ~building & ~draft
    dist = ndimage.distance_transform_edt(~draft) * CELL_M
    lab, count = ndimage.label(canopy, structure=np.ones((3, 3), bool))
    best = None
    best_n = 0
    for q in range(1, count + 1):
        near = (lab == q) & (dist <= LOBE_REACH_M)
        sub, k = ndimage.label(near, structure=np.ones((3, 3), bool))
        for s in range(1, k + 1):
            piece = sub == s
            if float(dist[piece].min()) > LOBE_TOUCH_M + CELL_M:
                continue
            if int(piece.sum()) > best_n:
                best, best_n = piece, int(piece.sum())
    if best is None or best_n * CELL_M * CELL_M < LOBE_MIN_M2:
        return None, "no canopy of 10 m2 within 1 m of the draft"
    joined = ndimage.binary_closing(draft | best, structure=np.ones((3, 3), bool))
    joined = ndimage.binary_fill_holes(joined | draft | best)
    lab2, _ = ndimage.label(joined)
    keep = lab2 == np.bincount(lab2[draft].ravel()).argmax()
    corners = lidar.trace_outline(keep)
    metres = [(f.west + i * CELL_M, f.south + j * CELL_M) for i, j in corners]
    return ring_lonlat(metres, lon, lat), f"{best_n * CELL_M * CELL_M:.0f} m2 of canopy joined"


# ------------------------------------------------------------------ (c) the draft made again


def without_tree_returns(points: shell.ShellPoints) -> shell.ShellPoints:
    """The points less every vegetation-classed point and every earlier return of a pulse that
    came back several times (the single and last returns kept)."""
    nr, rn = points.number_of_returns, points.return_number
    keep = ~np.isin(points.cls, VEG_CLASSES) & ((nr <= 1) | (rn >= nr))
    return shell.ShellPoints(
        points.x[keep],
        points.y[keep],
        points.z[keep],
        points.cls[keep],
        rn[keep],
        nr[keep],
        points.project,
        None if points.t is None else points.t[keep],
    )


# ------------------------------------------------------------------ the houses


def load_pictures(path: Path = PICTURES) -> dict[str, Any]:
    got: dict[str, Any] = lc._read(path)
    return got


def house_inputs(h: str) -> tuple[shell.ShellPoints, tuple[float, float]] | None:
    """The house's stored points (the survey and area the gather read) and the gather's datum
    move, or None with no stored points."""
    from evals import draft_shape_check as dsc
    from evals import measure_points

    house = dsc.load_houses().get(h)
    if house is None or house.points is None:
        return None
    return measure_points.load_points(house.points), house.shift


_HOUSES: dict[str, Any] = {}


def _houses() -> dict[str, Any]:
    from evals import draft_shape_check as dsc

    if not _HOUSES:
        _HOUSES.update(dsc.load_houses())
    return _HOUSES


def score_rows(pictures: Mapping[str, Any], only: Iterable[str] | None = None) -> dict[str, Any]:
    """Per drafted house: the draft's measures, each planted mistake's (section 171's three and
    a planted tree lobe), and why a house could not be read."""
    from evals import measure_points
    from evals import overhead_sam3 as s3

    wanted = None if only is None else set(only)
    rows: dict[str, Any] = {}
    for h, d in sorted(pictures.items()):
        if not d["drafted"] or (wanted is not None and h not in wanted):
            continue
        house = _houses().get(h)
        row: dict[str, Any] = {"split": d["split"], "reading": d["reading"]}
        if house is None or house.points is None:
            row["why"] = "no stored points for the survey the gather read"
            rows[h] = row
            continue
        pts = measure_points.load_points(house.points)
        lon, lat = (float(v) for v in d["pin"])
        shift = (float(house.shift[0]), float(house.shift[1]))
        row["project"] = pts.project
        row["classification"] = (house.shell or {}).get("classification")
        m = tree_measures(pts, d["roof"], lon, lat, shift)
        row["measures"] = m
        if m is None:
            row["why"] = "no ground class or no point under the draft"
        planted: dict[str, Any] = {}
        for kind, ring in s3.planted_of(d["roof"], lon, lat).items():
            planted[kind] = tree_measures(pts, ring, lon, lat, shift)
        lobe, why = planted_lobe(pts, d["roof"], lon, lat, shift)
        planted[LOBE] = tree_measures(pts, lobe, lon, lat, shift) if lobe else None
        row["lobe"] = {"ring": lobe, "why": why}
        row["planted"] = planted
        rows[h] = row
    return rows


LOBE: Final = "a planted lobe into the real canopy beside it"
PLANTED: Final = (cs.BREAKS[0], LOBE, cs.BREAKS[1], cs.BREAKS[2])


# ------------------------------------------------------------------ judging


@dataclass(frozen=True, slots=True)
class Rule:
    first: str
    line: float
    hidden: float | None
    second: str = "d_hidden"

    @property
    def id(self) -> str:
        h = "off" if self.hidden is None else f"{self.hidden:g}"
        return f"{self.first}>{self.line:g} | {self.second}>{h}"


def rules(second: str = "d_hidden") -> list[Rule]:
    """Every rule of research.md: each first side at each line, with the other side
    (``second``) at each of its lines or off; the other side alone; d_roof_out alone."""
    out = [
        Rule(first, line, hidden, second)
        for first in FIRST_SIDES
        for line in LINES
        for hidden in HIDDEN_LINES
    ]
    out += [Rule(second, line, None, second) for line in LINES]
    out += [Rule("d_roof_out", line, None, second) for line in LINES]
    return out


def tally(rows: Mapping[str, Any], houses: Iterable[str], rule: Rule) -> dict[str, Any]:
    """Wrong drafts caught, fitting and unclear drafts flagged (named), planted mistakes caught
    on the fitting drafts, over ``houses`` the rule can read."""
    res: dict[str, Any] = {
        "rule": rule.id,
        "wrong": [],
        "n_wrong": 0,
        "fits": [],
        "n_fits": 0,
        "unclear": [],
        "n_unclear": 0,
        "planted": {k: [0, 0] for k in PLANTED},
    }
    for h in sorted(houses):
        row = rows.get(h)
        if not row:
            continue
        v = flagged(row.get("measures"), rule.first, rule.line, rule.hidden, rule.second)
        if v is None:
            continue
        reading = row["reading"]
        kind = reading if reading in ("wrong", "fits") else "unclear"
        res[f"n_{kind}"] += 1
        if v:
            res[kind].append(h)
        if kind == "fits":
            for k, pm in (row.get("planted") or {}).items():
                pv = flagged(pm, rule.first, rule.line, rule.hidden, rule.second)
                if pv is not None:
                    res["planted"][k][1] += 1
                    res["planted"][k][0] += int(pv)
    return res


def choose(rows: Mapping[str, Any], second: str = "d_hidden") -> dict[str, Any]:
    """The rule written before the full score (research.md), on the development houses only:
    among the rules that flag at most :data:`NOISE_LIMIT` of the fitting drafts they read, the
    most planted strips and tree lobes caught together, then the most planted thirds, then the
    most fitting drafts read, then the higher line, then (d) off or higher."""
    dev = [h for h, r in rows.items() if r["split"] == "development"]
    best: tuple[tuple[Any, ...], dict[str, Any]] | None = None
    quiet = 0
    for rule in rules(second):
        t = tally(rows, dev, rule)
        if not t["n_fits"] or len(t["fits"]) / t["n_fits"] > NOISE_LIMIT:
            continue
        quiet += 1
        p = t["planted"]
        key = (
            p[cs.BREAKS[0]][0] + p[LOBE][0],
            p[cs.BREAKS[1]][0],
            t["n_fits"],
            rule.line,
            2.0 if rule.hidden is None else rule.hidden,
        )
        if best is None or key > best[0]:
            best = (
                key,
                {
                    "rule": rule.id,
                    "first": rule.first,
                    "line": rule.line,
                    "hidden": rule.hidden,
                    "second": rule.second,
                    "dev": t,
                },
            )
    if best is None:
        return {"chosen": None, "quiet_rules": 0}
    return {"chosen": best[1], "quiet_rules": quiet}


def per_measure_best(rows: Mapping[str, Any]) -> dict[str, Any]:
    """For the record: each first side's own development choice (the same rule, that measure
    only, with (d) on or off)."""
    dev = [h for h, r in rows.items() if r["split"] == "development"]
    out: dict[str, Any] = {}
    for first in (*FIRST_SIDES, "d_hidden", "d_roof_out"):
        best = None
        for rule in rules():
            if rule.first != first:
                continue
            t = tally(rows, dev, rule)
            if not t["n_fits"] or len(t["fits"]) / t["n_fits"] > NOISE_LIMIT:
                continue
            p = t["planted"]
            key = (
                p[cs.BREAKS[0]][0] + p[LOBE][0],
                p[cs.BREAKS[1]][0],
                rule.line,
                2.0 if rule.hidden is None else rule.hidden,
            )
            if best is None or key > best[0]:
                best = (key, rule)
        out[first] = (
            None
            if best is None
            else {"rule": best[1].id, "line": best[1].line, "hidden": best[1].hidden}
        )
    return out


# ------------------------------------------------------------------ pictures (private)

#: Cell colours of the pictures: what the returns say in each 1 m cell.
COLOURS: Final = {
    "empty": (255, 255, 255),
    "ground": (190, 190, 190),
    "roof": (215, 40, 40),
    "tree over roof": (200, 0, 200),
    "tree": (30, 150, 30),
    "rough": (250, 160, 20),
    "low": (225, 215, 150),
}


def cell_picture(
    points: shell.ShellPoints,
    rings: Mapping[str, Sequence[Sequence[float]]],
    lon: float,
    lat: float,
    shift_m: tuple[float, float],
    scale: int = 12,
    lines: Sequence[str] = (),
    show_hidden: bool = True,
) -> Any:
    """A picture of the returns cell by cell around the first ring (the draft), every ring of
    ``rings`` drawn over it (blue, then black, then cyan), and (d)'s joined roof under trees
    outlined in yellow. Returns a PIL image."""
    from PIL import Image, ImageDraw
    from scipy import ndimage

    names = list(rings)
    ring = ring_m(rings[names[0]], lon, lat)
    f = frame_of(points, ring, lon, lat, shift_m)
    assert f is not None
    r = returns_of(f)
    nx, ny = f.nx, f.ny
    draft = cells_in(ring, f)
    any_pt = r.count(np.ones(len(f.e), dtype=bool), nx, ny) > 0
    n_last = r.count(r.last, nx, ny)
    n_planar = r.count(r.planar, nx, ny)
    n_ground = r.count(r.last & r.ground_hit, nx, ny)
    n_el = r.count(r.last & r.elevated, nx, ny)
    canopy = first_last(f, r) | (r.count(r.veg & r.elevated, nx, ny) > 0)
    over = trees_over(f, r)
    ground = (n_last > 0) & (n_ground > CELL_SHARE * n_last)
    roof = n_planar > 0
    rough = (n_el > 0) & (n_planar < CELL_SHARE * n_el)
    band = 22 + 14 * len(lines)
    img = Image.new("RGB", (max(nx * scale, 640), ny * scale + band), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    for i in range(nx):
        for j in range(ny):
            if not any_pt[i, j]:
                kind = "empty"
            elif ground[i, j]:
                kind = "ground"
            elif roof[i, j]:
                kind = "tree over roof" if over[i, j] else "roof"
            elif canopy[i, j]:
                kind = "tree"
            elif rough[i, j]:
                kind = "rough"
            else:
                kind = "low"
            y = (ny - 1 - j) * scale
            dr.rectangle([i * scale, y, i * scale + scale - 1, y + scale - 1], fill=COLOURS[kind])
    if show_hidden:
        passable = (roof | ~any_pt | draft) & (
            ndimage.distance_transform_edt(~draft) * CELL_M <= HIDDEN_REACH_M
        )
        lab, _ = ndimage.label(passable, structure=np.ones((3, 3), bool))
        touching = sorted(set(np.unique(lab[draft]).tolist()) - {0})
        under = np.isin(lab, touching) & ~draft & roof & over
        for i, j in zip(*np.nonzero(under), strict=True):
            y = (ny - 1 - j) * scale
            dr.rectangle(
                [i * scale, y, i * scale + scale - 1, y + scale - 1], outline=(255, 220, 0), width=2
            )
    pen = [(0, 0, 255), (0, 0, 0), (0, 200, 200)]
    for q, name in enumerate(names):
        rr = ring_m(rings[name], lon, lat)
        pts = [((x - f.west) * scale, (ny - (y - f.south)) * scale) for x, y in rr]
        dr.line([*pts, pts[0]], fill=pen[q % 3], width=3)
    y0 = ny * scale + 4
    key = "  ".join(f"{k}" for k in COLOURS if k != "empty")
    dr.text(
        (4, y0),
        "cells: grey ground, red roof, magenta tree over roof, green tree, orange rough, sand low",
        fill=(0, 0, 0),
    )
    for q, text in enumerate(lines):
        dr.text((4, y0 + 14 * (q + 1)), text, fill=(0, 0, 0))
    del key
    return img


# ------------------------------------------------------------------ stages


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")


def score_stage(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rec.input("pictures", PICTURES)
    pictures = load_pictures()
    rows = score_rows(pictures, args.only.split(",") if args.only else None)
    _write(out / "rows.json", rows)
    read = [r for r in rows.values() if r.get("measures")]
    secs = [r["measures"]["seconds"] for r in read]
    summary = {
        "houses": len(rows),
        "read": len(read),
        "not_read": {h: r.get("why") for h, r in rows.items() if not r.get("measures")},
        "seconds_median": statistics.median(secs) if secs else None,
        "seconds_p90": float(np.percentile(secs, 90)) if secs else None,
        "lobes_planted": sum(1 for r in rows.values() if (r.get("planted") or {}).get(LOBE)),
    }
    _write(out / "summary.json", summary)
    rec.finish(summary)
    print(json.dumps(summary, indent=1)[:3000])
    return 0


def choose_stage(args: argparse.Namespace) -> int:
    score: Path = args.score
    rows = lc._read(score / "rows.json")
    got = choose(rows)
    got["rows_sha256"] = _sha(score / "rows.json")
    got["per_measure"] = per_measure_best(rows)
    _write(score / "chosen.json", got)
    dev = [h for h, r in rows.items() if r["split"] == "development"]
    sweep = [tally(rows, dev, rule) for rule in rules()]
    _write(score / "dev_sweep.json", sweep)
    print(json.dumps({k: v for k, v in got.items() if k != "per_measure"}, indent=1)[:4000])
    return 0


def heldout_stage(args: argparse.Namespace) -> int:
    score: Path = args.score
    target = score / "heldout.json"
    if target.exists():
        print("the held-out houses were scored already: refused", file=sys.stderr)
        return 2
    chosen = lc._read(score / "chosen.json")
    if chosen.get("rows_sha256") != _sha(score / "rows.json"):
        print("rows.json changed since the choice: refused", file=sys.stderr)
        return 2
    rows = lc._read(score / "rows.json")
    held = [h for h, r in rows.items() if r["split"] == "held_out"]
    out: dict[str, Any] = {"chosen": chosen["chosen"], "per_measure": {}}
    c = chosen["chosen"]
    if c is not None:
        out["held_out"] = tally(rows, held, Rule(c["first"], c["line"], c["hidden"]))
    for first, pm in (chosen.get("per_measure") or {}).items():
        if pm is None:
            continue
        rf = pm["rule"].split(" | ")[0].split(">")[0]
        out["per_measure"][first] = tally(rows, held, Rule(rf, pm["line"], pm["hidden"]))
    out["values"] = {
        h: {k: (rows[h].get("measures") or {}).get(k) for k in MEASURES} for h in sorted(held)
    }
    _write(target, out)
    print(json.dumps({k: v for k, v in out.items() if k != "values"}, indent=1)[:6000])
    return 0


def v2_stage(args: argparse.Namespace) -> int:
    """After the held-out score (190.6), for the record and not as a test: rows with
    ``d_coplanar`` (the hidden roof kept to the draft's own planes), the same choice on the
    development houses with ``d_coplanar`` as the other side, and the held-out houses read at
    it. The held-out houses had been looked at when ``d_coplanar`` was written."""
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    pictures = load_pictures()
    rows = score_rows(pictures)
    _write(out / "rows.json", rows)
    got = choose(rows, "d_coplanar")
    c = got["chosen"]
    held = [h for h, r in rows.items() if r["split"] == "held_out"]
    if c is not None:
        got["held_out_post_hoc"] = tally(
            rows, held, Rule(c["first"], c["line"], c["hidden"], "d_coplanar")
        )
    got["d_coplanar_alone"] = {
        f"{line:g}": {
            "development": tally(
                rows,
                [h for h in rows if h not in held],
                Rule("d_coplanar", line, None, "d_coplanar"),
            ),
            "held_out_post_hoc": tally(rows, held, Rule("d_coplanar", line, None, "d_coplanar")),
        }
        for line in LINES
    }
    _write(out / "chosen_v2.json", got)
    rec.finish({"chosen": None if c is None else c["rule"]})
    print(
        json.dumps(
            {
                "chosen": c and {k: v for k, v in c.items() if k != "dev"},
                "dev": c and c["dev"],
                "held_out_post_hoc": got.get("held_out_post_hoc"),
            },
            indent=1,
        )[:5000]
    )
    return 0


def fairfax_houses() -> list[dict[str, Any]]:
    """The 33 Fairfax houses of section 171 with the laser draft made as the product makes it
    (:func:`evals.combine_sources.laser`), its surveyed roof and the share of the draft outside
    the survey (section 175's lobe measure: over :data:`evals.overhead_check.LOBE_LINE` is a
    lobe), and the points."""
    from basis.domain import measure_drafts as md
    from basis.geo import datum
    from evals import outline_eval as oe
    from evals import outline_product as op
    from evals import overhead_check as oc

    data = DATA
    fx = lc._read(oc.COMBINE_RUN / "combine_sources.json")["fairfax"]["houses"]
    structures = lc._read(oc.COMBINE_RUN / "structures_fairfax.json")
    folder = data / "site_truth" / "lidar"
    from evals import site_truth as st

    cases, _ = oe.fairfax_cases(folder, st.FIXTURES)
    out = []
    for pid, pts, lon, lat, box in op.fairfax_inputs(folder, st.FIXTURES, {c.id for c in cases}):
        if pid not in fx:
            continue
        structure = structures.get(pid) if isinstance(structures, dict) else None
        las = cs.laser(pts, lon, lat, box, structure)
        roof = [list(p) for p in las.shell.roof_outline_lonlat]
        if len(roof) < 3:
            continue
        truth = ring_lonlat([tuple(p) for p in fx[pid]["rings"]["truth"]], lon, lat)
        own = md.overhead_measures({"roof_outline": roof}, {"outline": truth, "picture": "s"})
        out.append(
            {
                "id": pid,
                "lon": lon,
                "lat": lat,
                "box": box,
                "points": pts,
                "structure": structure,
                "shift": datum.lidar_shift_m(lat, lon),
                "roof": roof,
                "truth": truth,
                "truth_outside": None if own is None else round(own.draft_outside, 4),
                "truth_missed": None if own is None else round(own.picture_missed, 4),
                "lobe": own is not None and own.draft_outside > oc.LOBE_LINE,
                "stored_iou": None,
            }
        )
    return out


def fairfax_stage(args: argparse.Namespace) -> int:
    """The measures on the Fairfax laser drafts: lobes (over 20 % outside the survey) caught
    and good drafts flagged at the frozen rule, at the post-hoc one, and at each measure's own
    development choice; planted strips and lobes."""
    from evals import overhead_sam3 as s3

    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rows: dict[str, Any] = {}
    for hh in fairfax_houses():
        pts, lon, lat, shift = hh["points"], hh["lon"], hh["lat"], hh["shift"]
        m = tree_measures(pts, hh["roof"], lon, lat, shift)
        planted: dict[str, Any] = {}
        for kind, ring in s3.planted_of(hh["roof"], lon, lat).items():
            planted[kind] = tree_measures(pts, ring, lon, lat, shift)
        lobe, why = planted_lobe(pts, hh["roof"], lon, lat, shift)
        planted[LOBE] = tree_measures(pts, lobe, lon, lat, shift) if lobe else None
        rows[hh["id"]] = {
            "split": "fairfax",
            "reading": "wrong" if hh["lobe"] else "fits",
            "truth_outside": hh["truth_outside"],
            "truth_missed": hh["truth_missed"],
            "measures": m,
            "planted": planted,
            "lobe": {"ring": lobe, "why": why},
        }
    _write(out / "rows.json", rows)
    chosen = lc._read(args.score / "chosen.json")
    res: dict[str, Any] = {
        "houses": len(rows),
        "lobes": sorted(h for h, r in rows.items() if r["reading"] == "wrong"),
    }
    c = chosen["chosen"]
    res["frozen"] = tally(rows, rows, Rule(c["first"], c["line"], c["hidden"]))
    res["per_measure"] = {}
    for first, pm in (chosen.get("per_measure") or {}).items():
        if pm is None:
            continue
        rf = pm["rule"].split(" | ")[0].split(">")[0]
        res["per_measure"][first] = tally(rows, rows, Rule(rf, pm["line"], pm["hidden"]))
    v2 = args.score.parent / "v2" / "chosen_v2.json"
    if v2.is_file():
        c2 = lc._read(v2)["chosen"]
        if c2 is not None:
            res["post_hoc"] = tally(
                rows, rows, Rule(c2["first"], c2["line"], c2["hidden"], "d_coplanar")
            )
        res["d_coplanar_alone"] = {
            f"{x:g}": tally(rows, rows, Rule("d_coplanar", x, None, "d_coplanar")) for x in LINES
        }
    _write(out / "fairfax.json", res)
    rec.finish({"houses": len(rows)})
    print(json.dumps({k: v for k, v in res.items() if k != "d_coplanar_alone"}, indent=1)[:6000])
    return 0


def redraft_stage(args: argparse.Namespace) -> int:
    """(c): every coverage house drafted again from the points less vegetation classes and
    earlier returns (the gather's own read, grid outline, product settings), and the Fairfax
    laser drafts the same way, the area and overlap against the stored draft and (Fairfax)
    the survey."""
    from basis.config import Settings
    from basis.geo import polygons
    from evals import draft_shape_check as dsc
    from evals import measure_points

    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    pictures = load_pictures()
    cov: dict[str, Any] = {}
    for h, d in sorted(pictures.items()):
        if not d["drafted"]:
            continue
        house = _houses().get(h)
        if house is None or house.points is None:
            continue
        pts = measure_points.load_points(house.points)
        lon, lat = (float(v) for v in d["pin"])
        box = house.lidar.get("box_lonlat")
        t0 = time.perf_counter()
        before = dsc.derive_record(
            pts, (lon, lat), box, house.shift, house.structure, "grid", settings
        )
        after = dsc.derive_record(
            without_tree_returns(pts),
            (lon, lat),
            box,
            house.shift,
            house.structure,
            "grid",
            settings,
        )
        secs = time.perf_counter() - t0
        stored = d["roof"]
        r0 = before.get("roof_outline") or []
        r1 = after.get("roof_outline") or []
        same = len(r0) >= 3 and polygons.iou(ring_m(r0, lon, lat), ring_m(stored, lon, lat)) > 0.999
        row: dict[str, Any] = {
            "split": d["split"],
            "reading": d["reading"],
            "read_equals_stored": same,
            "code_before": before.get("code"),
            "code_after": after.get("code"),
            "area_before_m2": before.get("roof_plan_m2"),
            "area_after_m2": after.get("roof_plan_m2"),
            "seconds_both": round(secs, 3),
        }
        if len(r0) >= 3 and len(r1) >= 3:
            row["iou"] = round(polygons.iou(ring_m(r0, lon, lat), ring_m(r1, lon, lat)), 4)
        cov[h] = row
    fair: dict[str, Any] = {}
    for hh in fairfax_houses():
        pts, lon, lat = hh["points"], hh["lon"], hh["lat"]
        las = cs.laser(without_tree_returns(pts), lon, lat, hh["box"], hh["structure"])
        r1 = [list(p) for p in las.shell.roof_outline_lonlat]
        truth = ring_m(hh["truth"], lon, lat)
        r0m = ring_m(hh["roof"], lon, lat)
        row = {
            "lobe": hh["lobe"],
            "truth_area_m2": round(abs(_area(truth)), 1),
            "area_before_m2": round(abs(_area(r0m)), 1),
            "iou_before": round(polygons.iou(r0m, truth), 4),
            "code_after": las.shell.code,
        }
        if len(r1) >= 3:
            r1m = ring_m(r1, lon, lat)
            row["area_after_m2"] = round(abs(_area(r1m)), 1)
            row["iou_after"] = round(polygons.iou(r1m, truth), 4)
        fair[hh["id"]] = row
    doc = {"coverage": cov, "fairfax": fair, "summary": redraft_summary(cov, fair)}
    _write(out / "redraft.json", doc)
    rec.finish(doc["summary"])
    print(json.dumps(doc["summary"], indent=1)[:5000])
    return 0


def _area(ring: Sequence[tuple[float, float]]) -> float:
    a = 0.0
    for (x0, y0), (x1, y1) in zip(ring, [*ring[1:], ring[0]], strict=True):
        a += x0 * y1 - x1 * y0
    return a / 2.0


def redraft_summary(cov: Mapping[str, Any], fair: Mapping[str, Any]) -> dict[str, Any]:
    changed = {
        h: r
        for h, r in cov.items()
        if r.get("iou") is None or r["iou"] < 0.999 or r["code_before"] != r["code_after"]
    }
    out: dict[str, Any] = {
        "coverage_houses": len(cov),
        "coverage_read_equals_stored": sum(1 for r in cov.values() if r["read_equals_stored"]),
        "coverage_changed": len(changed),
        "coverage_changed_houses": {
            h: {
                k: r.get(k)
                for k in (
                    "reading",
                    "split",
                    "iou",
                    "area_before_m2",
                    "area_after_m2",
                    "code_before",
                    "code_after",
                )
            }
            for h, r in sorted(changed.items())
        },
    }
    errs_b = [
        abs(r["area_before_m2"] / r["truth_area_m2"] - 1) * 100
        for r in fair.values()
        if r.get("area_after_m2")
    ]
    errs_a = [
        abs(r["area_after_m2"] / r["truth_area_m2"] - 1) * 100
        for r in fair.values()
        if r.get("area_after_m2")
    ]
    out["fairfax_houses"] = len(fair)
    out["fairfax_drafted_after"] = len(errs_a)
    out["fairfax_area_err_mean_before"] = round(statistics.fmean(errs_b), 2) if errs_b else None
    out["fairfax_area_err_mean_after"] = round(statistics.fmean(errs_a), 2) if errs_a else None
    out["fairfax_iou_mean_before"] = (
        round(
            statistics.fmean(
                r["iou_before"] for r in fair.values() if r.get("iou_after") is not None
            ),
            4,
        )
        if fair
        else None
    )
    out["fairfax_iou_mean_after"] = (
        round(
            statistics.fmean(
                r["iou_after"] for r in fair.values() if r.get("iou_after") is not None
            ),
            4,
        )
        if fair
        else None
    )
    out["fairfax_changed"] = sorted(
        h
        for h, r in fair.items()
        if r.get("iou_after") is None or abs(r["iou_after"] - r["iou_before"]) > 1e-4
    )
    return out


def other_verdicts() -> dict[str, dict[str, bool]]:
    """Each earlier check's verdict per drafted coverage house it read, at the line its own
    section chose: section 173's footprint rule, section 175's Mask2Former (public, 0.16 m or
    finer, 20 % outside), section 188's SAM 3 "building" (public 30 %, Google 20 %), section
    189's two-sided joined outlines (public merge_1_edge3 30 % / 60 %, Google merge_1_s0.3
    20 % / 30 %), section 181's Earth outline (1 m reach, 20 %)."""
    pictures = load_pictures()
    out: dict[str, dict[str, bool]] = {
        k: {}
        for k in ("173", "175", "188 public", "188 google", "189 public", "189 google", "181 earth")
    }
    for h, d in pictures.items():
        if d["drafted"] and d.get("shape_173_flags") is not None:
            out["173"][h] = bool(d["shape_173_flags"])
    ov = lc._read(OVERHEAD_SCORE)["coverage"]
    for h, d in ov.items():
        pm = ((d.get("pictures") or {}).get("public") or {}).get("measures")
        if d.get("drafted") and pm:
            out["175"][h] = pm["draft_outside"] > 0.20
    two = lc._read(TWO_SIDED_ROWS)
    for h, row in two.items():
        for pic, (c188, o188), (c189, o189, m189) in (
            ("public", ("building", 0.30), ("merge_1_edge3", 0.30, 0.60)),
            ("google", ("building", 0.20), ("merge_1_s0.3", 0.20, 0.30)),
        ):
            e = row.get(pic)
            if not e:
                continue
            a = e["candidates"][c188].get("measures")
            if a:
                out[f"188 {pic}"][h] = a["outside"] > o188
            b = e["candidates"][c189].get("measures")
            if b:
                out[f"189 {pic}"][h] = b["outside"] > o189 or b["missed"] > m189
    earth = lc._read(EARTH_STRIP)
    rule = next(
        r
        for r in earth["rules"]
        if r["outline"] == "product outline" and r["reach_m"] == 1.0 and r["line"] == 0.2
    )
    for x in earth["houses"]:
        got = (
            ((x.get("outlines") or {}).get("product outline") or {})
            .get("reach 1 m", {})
            .get("draft")
        )
        if got is not None:
            out["181 earth"][x["house"]] = x["house"] in set(rule["wrong_caught"]) | set(
                rule["fits_flagged"]
            )
    return out


def compare_stage(args: argparse.Namespace) -> int:
    """Section 190's side-by-side: this check (the frozen rule, and the post-hoc one) and each
    earlier check on the houses each reads, and pairwise on the houses both read."""
    rows = lc._read(args.score / "rows.json")
    v2 = lc._read(args.v2 / "rows.json")
    frozen = lc._read(args.score / "chosen.json")["chosen"]
    post = lc._read(args.v2 / "chosen_v2.json")["chosen"]
    ours: dict[str, dict[str, bool]] = {"190 frozen": {}, "190 post hoc": {}}
    for h, r in rows.items():
        fv = flagged(r.get("measures"), frozen["first"], frozen["line"], frozen["hidden"])
        if fv is not None:
            ours["190 frozen"][h] = fv
        w = flagged(
            v2[h].get("measures"), post["first"], post["line"], post["hidden"], "d_coplanar"
        )
        if w is not None:
            ours["190 post hoc"][h] = w
    every = {**ours, **other_verdicts()}
    readings = {h: r["reading"] for h, r in rows.items()}

    def summary(verdicts: Mapping[str, bool], houses: Iterable[str]) -> dict[str, Any]:
        hs = [h for h in houses if h in verdicts]
        wrong = [h for h in hs if readings.get(h) == "wrong"]
        fits = [h for h in hs if readings.get(h) == "fits"]
        return {
            "houses": len(hs),
            "wrong_caught": sorted(h for h in wrong if verdicts[h]),
            "wrong_read": len(wrong),
            "fits_flagged": sorted(h for h in fits if verdicts[h]),
            "fits_read": len(fits),
        }

    alone = {name: summary(vs, vs) for name, vs in every.items()}
    pairs: dict[str, dict[str, Any]] = {}
    for name, vs in every.items():
        if name.startswith("190"):
            continue
        both = set(vs) & set(ours["190 frozen"])
        pairs[name] = {
            "houses": len(both),
            name: summary(vs, both),
            "190 frozen": summary(ours["190 frozen"], both),
            "190 post hoc": summary(ours["190 post hoc"], both),
        }
    doc = {"alone": alone, "same_houses": pairs}
    _write(args.out / "compare.json", doc)
    for name, s_ in alone.items():
        print(
            name,
            s_["houses"],
            "wrong",
            s_["wrong_caught"],
            "of",
            s_["wrong_read"],
            "fits",
            len(s_["fits_flagged"]),
            "of",
            s_["fits_read"],
            s_["fits_flagged"],
        )
    for name, p_ in pairs.items():
        print(
            "SAME",
            name,
            p_["houses"],
            {
                k: (got["wrong_caught"], len(got["fits_flagged"]), got["fits_read"])
                for k, got in p_.items()
                if k != "houses"
            },
        )
    return 0


def points_picture(
    points: shell.ShellPoints,
    roof_lonlat: Sequence[Sequence[float]] | None,
    lon: float,
    lat: float,
    shift_m: tuple[float, float],
    around: Sequence[Sequence[float]],
    scale: int = 12,
    lines: Sequence[str] = (),
) -> Any:
    """The points from above over the same frame as :func:`cell_picture` (``around``: the draft
    that sets the frame), coloured by height above the ground (grey the ground, then yellow to
    red), earlier returns of multi-return pulses drawn as green rings; the roof outline in blue
    when given."""
    from PIL import Image, ImageDraw

    ring = ring_m(around, lon, lat)
    f = frame_of(points, ring, lon, lat, shift_m)
    assert f is not None
    r = returns_of(f)
    w, h = f.nx * scale, f.ny * scale
    band = 22 + 14 * len(lines)
    img = Image.new("RGB", (max(w, 640), h + band), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    order = np.argsort(f.z)
    for i in order:
        x = (f.e[i] - f.west) * scale
        y = (f.ny - (f.n[i] - f.south)) * scale
        a = float(f.hag[i])
        if a < GROUND_HIT_M:
            col = (185, 185, 185)
        else:
            t = min(1.0, max(0.0, (a - 1.0) / 9.0))
            col = (int(250 - 40 * t), int(220 - 200 * t), int(80 - 60 * t))
        rad = 2
        dr.ellipse([x - rad, y - rad, x + rad, y + rad], fill=col)
        if r.earlier[i] and r.elevated[i]:
            dr.ellipse([x - rad - 1, y - rad - 1, x + rad + 1, y + rad + 1], outline=(0, 140, 0))
    if roof_lonlat is not None:
        rr = ring_m(roof_lonlat, lon, lat)
        pts = [((x - f.west) * scale, (f.ny - (y - f.south)) * scale) for x, y in rr]
        dr.line([*pts, pts[0]], fill=(0, 0, 255), width=3)
    for q, text in enumerate(lines):
        dr.text((4, h + 4 + 14 * q), text, fill=(0, 0, 0))
    return img


def founder_stage(args: argparse.Namespace) -> int:
    """Numbered steps for one house (private): the points, the drafted roof on them, what the
    returns say cell by cell, and the check's reading in words."""
    pictures = load_pictures()
    rows = lc._read(args.score / "rows.json")
    v2rows = lc._read(args.v2 / "rows.json") if (args.v2 / "rows.json").is_file() else rows
    frozen = lc._read(args.score / "chosen.json")["chosen"]
    h = args.house
    got = house_inputs(h)
    assert got is not None
    pts, shift = got
    d = pictures[h]
    lon, lat = (float(v) for v in d["pin"])
    m = rows[h]["measures"]
    m2 = v2rows[h]["measures"]
    out: Path = args.out / f"{h}_{args.label}"
    out.mkdir(parents=True, exist_ok=True)
    verdict = flagged(m, frozen["first"], frozen["line"], frozen["hidden"])
    steps = [
        (
            points_picture(
                pts,
                None,
                lon,
                lat,
                shift,
                d["roof"],
                lines=[
                    f"1. The laser points over the lot ({h}, read by section 173: {d['reading']}).",
                    "Grey: the pulse reached the ground. Yellow to red: higher above the ground.",
                    "Green rings: a pulse that came back more than once (it went through leaves).",
                ],
            ),
            "01_points.png",
        ),
        (
            points_picture(
                pts,
                d["roof"],
                lon,
                lat,
                shift,
                d["roof"],
                lines=[
                    "2. The roof Basis drafted from these points (blue).",
                    f"Plan area {m['draft_m2']:.0f} m2 on 1 m cells.",
                ],
            ),
            "02_draft.png",
        ),
        (
            cell_picture(
                pts,
                {"draft": d["roof"]},
                lon,
                lat,
                shift,
                lines=[
                    "3. What the returns say in each 1 m cell: red a flat surface over 2 m (roof),",
                    "magenta a roof with a tree over it, green a tree, grey the ground.",
                    "Yellow squares: roof under a tree just outside the draft, joined to it.",
                ],
                show_hidden=True,
            ),
            "03_returns.png",
        ),
        (
            cell_picture(
                pts,
                {"draft": d["roof"]},
                lon,
                lat,
                shift,
                lines=[
                    "4. The check's reading.",
                    f"Ground inside the draft: {m['e_ground']:.0%} of it "
                    f"(flag over {frozen['line']:.0%}).",
                    f"Roof under trees just outside it: {m['d_hidden']:.0%} of its area "
                    f"(flag over {frozen['hidden']:.0%});",
                    f"of that, on the draft's own roof planes: {m2.get('d_coplanar', 0):.0%}.",
                    "Verdict: "
                    + ("flagged for the engineer to look at." if verdict else "passes."),
                ],
                show_hidden=True,
            ),
            "04_verdict.png",
        ),
    ]
    for img, name in steps:
        img.save(out / name)
    (out / "README.txt").write_text(args.note + "\n", encoding="utf-8")
    print(out)
    return 0


def draw_stage(args: argparse.Namespace) -> int:
    """A cell picture of each named house's draft (and its planted lobe where one was
    planted), with its measures, into ``--out``."""
    pictures = load_pictures()
    rows = lc._read(args.score / "rows.json") if (args.score / "rows.json").is_file() else {}
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    for h in args.houses.split(","):
        got = house_inputs(h)
        if got is None:
            continue
        pts, shift = got
        d = pictures[h]
        lon, lat = (float(v) for v in d["pin"])
        m = (rows.get(h) or {}).get("measures") or {}
        text = [
            f"{h} ({d['reading']}, {d['split']}) draft blue",
            "  ".join(
                f"{k} {m.get(k)}"
                for k in ("a_multi", "a_veg", "b_rough", "b_offplane", "e_ground", "e_open")
            ),
            f"d_hidden {m.get('d_hidden')} (yellow cells)  d_roof_out {m.get('d_roof_out')}",
        ]
        img = cell_picture(pts, {"draft": d["roof"]}, lon, lat, shift, lines=text)
        img.save(out / f"{h}.png")
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="evals.lidar_tree_returns")
    sub = p.add_subparsers(dest="stage", required=True)
    s = sub.add_parser("score")
    s.add_argument("--out", type=Path, default=ROOT / "score")
    s.add_argument("--only", default="")
    for name in ("choose", "heldout"):
        c = sub.add_parser(name)
        c.add_argument("--score", type=Path, default=ROOT / "score")
    v2 = sub.add_parser("v2")
    v2.add_argument("--out", type=Path, default=ROOT / "v2")
    fx = sub.add_parser("fairfax")
    fx.add_argument("--out", type=Path, default=ROOT / "fairfax")
    fx.add_argument("--score", type=Path, default=ROOT / "score")
    rd = sub.add_parser("redraft")
    rd.add_argument("--out", type=Path, default=ROOT / "redraft")
    cp = sub.add_parser("compare")
    cp.add_argument("--score", type=Path, default=ROOT / "score")
    cp.add_argument("--v2", type=Path, default=ROOT / "v2")
    cp.add_argument("--out", type=Path, default=ROOT / "compare")
    fo = sub.add_parser("founder")
    fo.add_argument("--score", type=Path, default=ROOT / "score")
    fo.add_argument("--v2", type=Path, default=ROOT / "v2")
    fo.add_argument("--out", type=Path, default=ROOT / "founder")
    fo.add_argument("--house", required=True)
    fo.add_argument("--label", required=True)
    fo.add_argument("--note", default="")
    dw = sub.add_parser("draw")
    dw.add_argument("--score", type=Path, default=ROOT / "score")
    dw.add_argument("--out", type=Path, default=ROOT / "changes")
    dw.add_argument("--houses", required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stages = {
        "score": score_stage,
        "choose": choose_stage,
        "heldout": heldout_stage,
        "draw": draw_stage,
        "v2": v2_stage,
        "fairfax": fairfax_stage,
        "redraft": redraft_stage,
        "compare": compare_stage,
        "founder": founder_stage,
    }
    return stages[args.stage](args)


if __name__ == "__main__":
    raise SystemExit(main())
