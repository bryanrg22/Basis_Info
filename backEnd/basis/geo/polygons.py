"""Exact comparisons of two simple polygons in ground metres (EVAL_REPORT 173).

Moved here from ``evals.outline_eval`` (EVAL_REPORT 104 onwards), where every outline section
scored its candidates with them, so the product's shape check of a lidar draft against the
footprint on record (:func:`basis.domain.measure_drafts.shape_verdict`) measures exactly what
those sections measured. ``evals.outline_eval`` imports them from here under the same names.

* :func:`intersection_area`: the exact area two simple polygons share, by Green's theorem (no
  raster); :func:`iou` the shared area over the joined area;
* :func:`centroid`: the area centroid;
* :func:`distance_to`, :func:`sample_boundary`, :func:`hausdorff`: the boundary distance both
  ways, the worst of which is the Hausdorff distance;
* :func:`aligned_iou`: the overlap once one polygon is moved onto the other by up to a few
  metres (a reference drawn from imagery sits off the lidar's building: EVAL_REPORT 154.3).

Pure numpy; a house's rings take well under a millisecond.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from basis.geo import outline as ol

Array = NDArray[np.float64]


def closed(ring: Sequence[tuple[float, float]]) -> Array:
    """The ring counter-clockwise as an array, a corner repeated in a row kept once (a GeoJSON
    ring repeats its first corner at the end: a zero-length edge, which the edge tests divide
    by). Neither the area nor the boundary changes."""
    out: list[tuple[float, float]] = []
    for x, y in ring:
        p = (float(x), float(y))
        if not out or p != out[-1]:
            out.append(p)
    while len(out) > 1 and out[-1] == out[0]:
        out.pop()
    return np.asarray(ol.ccw(out), dtype=np.float64)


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
        if rr == 0.0:  # a zero-length edge (``closed`` removes them): nothing to cut
            out.append(np.asarray([0.0, 1.0]))
            continue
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
    a, b = closed(a_ring), closed(b_ring)
    if len(a) < 3 or len(b) < 3:
        return 0.0
    origin = a.mean(axis=0)
    a, b = a - origin, b - origin
    twice = _inside_pieces(a, b, keep_same_direction=True) + _inside_pieces(
        b, a, keep_same_direction=False
    )
    return max(0.0, twice / 2.0)


def iou(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> float:
    """The shared area over the joined area (1: the same polygon; 0: apart)."""
    inter = intersection_area(a, b)
    union = abs(ol.signed_area(a)) + abs(ol.signed_area(b)) - inter
    return inter / union if union > 0 else 0.0


def centroid(ring: Sequence[tuple[float, float]]) -> tuple[float, float]:
    """The area centroid (the corners' mean for a ring with no area)."""
    p = closed(ring)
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


def sample_boundary(ring: Array, step: float) -> Array:
    """Points along the ring's boundary at most ``step`` apart, the corners included."""
    out = []
    n = len(ring)
    for k in range(n):
        a, b = ring[k], ring[(k + 1) % n]
        m = max(1, math.ceil(math.dist(a, b) / step))
        t = np.arange(m)[:, None] / m
        out.append(a + t * (b - a))
    return np.vstack(out)


def hausdorff(
    a_ring: Sequence[tuple[float, float]],
    b_ring: Sequence[tuple[float, float]],
    step: float = 0.1,
) -> float:
    """The Hausdorff distance between two rings' boundaries: the farthest any point of one
    boundary lies from the other (each boundary sampled every ``step`` metres, so it is exact
    to ``step / 2``)."""
    a, b = closed(a_ring), closed(b_ring)
    if len(a) < 2 or len(b) < 2:
        return math.inf
    ab = distance_to(sample_boundary(a, step), b)[0]
    ba = distance_to(sample_boundary(b, step), a)[0]
    return float(max(ab.max(), ba.max()))


#: The raster :func:`aligned_iou` lays both polygons on (m): an overlap to about a percent on
#: a house, and a move to a quarter metre.
ALIGN_CELL_M = 0.25


def _cell_mask(
    ring: Array, x0: float, y0: float, nx: int, ny: int, cell: float
) -> NDArray[np.bool_]:
    xs = x0 + (np.arange(nx) + 0.5) * cell
    ys = y0 + (np.arange(ny) + 0.5) * cell
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    q = np.column_stack([gx.ravel(), gy.ravel()])
    return points_in(q, ring).reshape(nx, ny)


def aligned_iou(
    a_ring: Sequence[tuple[float, float]],
    b_ring: Sequence[tuple[float, float]],
    reach_m: float,
    cell: float = ALIGN_CELL_M,
) -> tuple[float, tuple[float, float]]:
    """The largest overlap (shared area over joined area) of ``a`` with ``b`` moved by up to
    ``reach_m`` east and north, and that move (metres east, north). Both polygons are laid on
    ``cell`` cells (a cell is inside when its centre is) and every whole-cell move is tried at
    once by an FFT cross-correlation, so the overlap is the cells' and the move is to a cell.
    ``(0.0, (0.0, 0.0))`` for a ring with no cell."""
    from scipy import signal

    a, b = closed(a_ring), closed(b_ring)
    if len(a) < 3 or len(b) < 3:
        return 0.0, (0.0, 0.0)
    both = np.vstack([a, b])
    pad = reach_m + 2 * cell
    x0, y0 = both.min(axis=0) - pad
    x1, y1 = both.max(axis=0) + pad
    nx, ny = int(math.ceil((x1 - x0) / cell)), int(math.ceil((y1 - y0) / cell))
    ma = _cell_mask(a, x0, y0, nx, ny, cell).astype(np.float64)
    mb = _cell_mask(b, x0, y0, nx, ny, cell).astype(np.float64)
    na, nb = float(ma.sum()), float(mb.sum())
    if na == 0 or nb == 0:
        return 0.0, (0.0, 0.0)
    # shared[i, j]: the cells a and b share with b moved by (i - nx + 1, j - ny + 1) cells.
    shared = signal.correlate(ma, mb, mode="full", method="fft")
    r = int(math.floor(reach_m / cell + 1e-9))
    ci, cj = nx - 1, ny - 1
    di, dj = np.meshgrid(np.arange(-r, r + 1), np.arange(-r, r + 1), indexing="ij")
    within = (di * di + dj * dj) * cell * cell <= reach_m * reach_m + 1e-9
    # The overlaps come from an FFT, so an empty overlap can come back as a tiny negative
    # number; an overlap is never below 0 (and + 0.0 turns -0.0 into 0.0).
    window = np.clip(np.round(shared[ci - r : ci + r + 1, cj - r : cj + r + 1], 6), 0.0, None) + 0.0
    window = np.where(within, window, -1.0)
    # The largest overlap; among moves that tie, the shortest (no move when none helps).
    best = float(window.max())
    ties = np.argwhere(window == best)
    k = min(ties, key=lambda t: ((t[0] - r) ** 2 + (t[1] - r) ** 2, t[0], t[1]))
    move = (float((k[0] - r) * cell), float((k[1] - r) * cell))
    return best / (na + nb - best), move


__all__ = [
    "ALIGN_CELL_M",
    "aligned_iou",
    "centroid",
    "closed",
    "distance_to",
    "hausdorff",
    "intersection_area",
    "iou",
    "points_in",
    "sample_boundary",
]
