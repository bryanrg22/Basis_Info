"""Roof outlines from a building's lidar points: the candidates the outline harness compares
(:mod:`evals.outline_eval`). The default outline is :func:`basis.geo.lidar.trace_outline` then
:func:`basis.geo.lidar.simplify_ring` on the 0.5 m north-up cell mask (EVAL_REPORT 104.2),
which :func:`grid_outline` reproduces at ``theta=0``; with ``GEO_LIDAR_OUTLINE=alpha`` the lidar
summary and the shell draw :func:`alpha_shape` instead (:func:`basis.geo.lidar.alpha_ring`,
EVAL_REPORT 129.2). The other candidates are called by the harness only.

Every function is pure (no I/O) and deterministic, works in ground metres (east, north) and
returns a ring as a list of ``(east, north)`` corners, counter-clockwise, the first not repeated;
an empty list where it cannot draw one (too few points, all on a line, a result that crosses
itself where no fallback is defined).

**The standard each follows** (links in the harness's EVAL_REPORT section):

* *Grid tracing* (:func:`grid_outline`): the building's points binned on square cells, closed
  once with a 3 x 3 square and hole-filled (as :func:`basis.geo.lidar.measure`), the cells'
  boundary traced and simplified by Douglas-Peucker at one cell's diagonal. With ``theta`` the
  grid is laid along the building's own direction (the points are turned by ``-theta`` before
  binning and the ring turned back), so a straight eave at a few degrees off north is one edge
  rather than a staircase cut into kinks.
* *The dominant direction* (:func:`dominant_direction`): the search of Zhang, Yan and Chen
  (IEEE TGRS 2006): the rotation in [0, 90) degrees minimising the length-weighted angle of the
  edges to the two perpendicular axes, refined as the length-weighted mean deviation of the
  edges within ``REFINE_DEG`` of them.
* *Alpha shapes* (:func:`alpha_shape`; Edelsbrunner, Kirkpatrick and Seidel 1983): the
  Delaunay triangles whose circumradius is under ``radius``, their union's outer boundary.
  The building-outline papers tie the radius to the mean point spacing L: between L and 2L
  (Shen Wei 2008), 1.5 L (He, Zhang and Fraser 2014).
* *Minimum-area rectangle* (:func:`min_area_rectangle`; Freeman and Shapira 1975): the floor
  a naive box scores.
* *Orthogonal regularization* (:func:`regularize`; the right-angles case of Sampath and Shan
  2007, Esri's RIGHT_ANGLES): every edge snapped to the nearer of the two perpendicular
  directions on the line through its midpoint, consecutive edges of one direction merged
  (offsets weighted by length; a step of ``min_edge`` or more between them kept as a short
  perpendicular edge), then the shortest edge under ``min_edge`` removed and its two neighbours
  merged, until none is left or four edges remain; the corners are the lines' intersections.
* *Boundary line fitting* (:func:`fit_lines`; Sampath and Shan 2007 without the constraints):
  the ordered boundary points split into straight runs by Douglas-Peucker, a total-least-
  squares line fitted to every point of each run, neighbouring runs within ``merge_deg`` of
  each other fitted as one, runs under ``MIN_RUN_M`` dropped, the corners the lines'
  intersections.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final, NamedTuple

import numpy as np
from numpy.typing import NDArray

from basis.domain.traced import ring_problem
from basis.geo import lidar

Ring = list[tuple[float, float]]
Array = NDArray[np.float64]

SEARCH_STEP_DEG: Final = 0.5
REFINE_DEG: Final = 15.0
MIN_EDGE_M: Final = 1.0
MERGE_DEG: Final = 10.0
# Runs shorter than this are dropped before the lines are intersected (Albers, Kada and
# Wichmann 2016 drop segments under 1.5 m).
MIN_RUN_M: Final = 1.5
# A fitted corner farther than this from the boundary it was fitted to is two nearly parallel
# lines meeting far off (found on a real roof: a corner 30 m out); the fit is not used.
MAX_CORNER_OFF_M: Final = 2.0


# ------------------------------------------------------------------ small helpers


def signed_area(ring: Sequence[tuple[float, float]]) -> float:
    """The shoelace area, positive counter-clockwise (centred on the first corner, so rings
    far from the origin keep their digits)."""
    p = np.asarray(ring, dtype=np.float64)
    if len(p) < 3:
        return 0.0
    p = p - p[0]
    x, y = p[:, 0], p[:, 1]
    return float(0.5 * (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def ccw(ring: Sequence[tuple[float, float]]) -> Ring:
    """The ring counter-clockwise."""
    out = [(float(x), float(y)) for x, y in ring]
    return out[::-1] if signed_area(out) < 0 else out


def rotate(xy: Array, theta: float) -> Array:
    """Points turned counter-clockwise by ``theta`` radians about the origin."""
    c, s = math.cos(theta), math.sin(theta)
    p = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
    return np.column_stack([c * p[:, 0] - s * p[:, 1], s * p[:, 0] + c * p[:, 1]])


def mean_spacing(points: int, area_m2: float) -> float:
    """The mean point spacing of ``points`` spread over ``area_m2``: sqrt(area / points)."""
    if points <= 0 or area_m2 <= 0:
        raise ValueError("spacing needs points and an area")
    return math.sqrt(area_m2 / points)


def is_simple_ccw(ring: Sequence[tuple[float, float]]) -> bool:
    """Whether the ring is a simple polygon (no edge crossing or touching another, no repeated
    corner: :func:`basis.domain.traced.ring_problem`) drawn counter-clockwise."""
    return len(ring) >= 3 and ring_problem(ring) is None and signed_area(ring) > 0


def _valid(ring: Ring) -> bool:
    return is_simple_ccw(ring)


# ------------------------------------------------------------------ the dominant direction


def dominant_direction(ring: Sequence[tuple[float, float]]) -> float:
    """The building's direction in radians, in [0, pi/2): the rotation of a pair of
    perpendicular axes that the ring's edges lie closest to (Zhang, Yan and Chen 2006: the
    length-weighted angle to the nearer axis, minimised over a ``SEARCH_STEP_DEG`` search),
    refined as the length-weighted mean signed deviation of the edges within ``REFINE_DEG`` of
    the axes. 0 for a ring with no edge."""
    p = np.asarray(ring, dtype=np.float64)
    if len(p) < 2:
        return 0.0
    d = np.roll(p, -1, axis=0) - p
    length = np.hypot(d[:, 0], d[:, 1])
    keep = length > 0
    if not keep.any():
        return 0.0
    angle = np.mod(np.arctan2(d[keep, 1], d[keep, 0]), math.pi / 2)
    w = length[keep]

    def deviation(phi: float) -> NDArray[np.float64]:
        dev = np.mod(angle - phi + math.pi / 4, math.pi / 2) - math.pi / 4
        return np.asarray(dev, dtype=np.float64)

    grid = np.radians(np.arange(0.0, 90.0, SEARCH_STEP_DEG))
    cost = [float(np.sum(w * np.abs(deviation(float(phi))))) for phi in grid]
    phi = float(grid[int(np.argmin(cost))])
    dev = deviation(phi)
    near = np.abs(dev) <= math.radians(REFINE_DEG)
    if near.any():
        phi += float(np.sum(w[near] * dev[near]) / np.sum(w[near]))
    return float(np.mod(phi, math.pi / 2))


# ------------------------------------------------------------------ grid tracing


def cell_mask(xy: Array, cell: float) -> tuple[NDArray[np.bool_], float, float] | None:
    """The points binned on ``cell`` cells from their own lower-left corner (less one cell),
    closed once with a 3 x 3 square, hole-filled, the largest connected part kept: the mask
    and the west and south edges of its first cell. ``None`` without points."""
    from scipy import ndimage

    p = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
    if len(p) == 0:
        return None
    west = float(np.floor(p[:, 0].min() / cell) * cell - 2 * cell)
    south = float(np.floor(p[:, 1].min() / cell) * cell - 2 * cell)
    i = ((p[:, 0] - west) / cell).astype(np.int64)
    j = ((p[:, 1] - south) / cell).astype(np.int64)
    grid = np.zeros((int(i.max()) + 3, int(j.max()) + 3), dtype=bool)
    grid[i, j] = True
    grid = ndimage.binary_closing(grid, structure=np.ones((3, 3)), border_value=0)
    grid = ndimage.binary_fill_holes(grid)
    labels, count = ndimage.label(grid)
    if count == 0:
        return None
    sizes = ndimage.sum(grid, labels, range(1, count + 1))
    return labels == (int(np.argmax(sizes)) + 1), west, south


def trace_cells(
    mask: NDArray[np.bool_],
    *,
    west: float,
    south: float,
    cell: float,
    tolerance: float | None = None,
) -> Ring:
    """Production's outline of a cell mask (:func:`basis.geo.lidar.trace_outline`, then
    :func:`basis.geo.lidar.simplify_ring` at ``tolerance``, default one cell's diagonal; the
    unsimplified corners where the simplification is not a simple ring), in metres."""
    corners = lidar.trace_outline(mask)
    metres = [(west + i * cell, south + j * cell) for i, j in corners]
    if len(metres) < 3:
        return []
    tol = cell * math.sqrt(2) if tolerance is None else tolerance
    simple = lidar.simplify_ring(metres, tol)
    if len(simple) < 3 or ring_problem(simple) is not None:
        simple = metres
    return simple


def grid_outline(
    xy: Array, *, cell: float = lidar.CELL_M, theta: float = 0.0, tolerance: float | None = None
) -> Ring:
    """The points' outline traced on ``cell`` cells laid at ``theta`` radians (0: north-up,
    today's grid): the points turned by ``-theta``, binned, closed, hole-filled and traced
    (:func:`cell_mask`, :func:`trace_cells`), the ring turned back by ``theta``."""
    turned = rotate(xy, -theta) if theta else np.asarray(xy, dtype=np.float64).reshape(-1, 2)
    got = cell_mask(turned, cell)
    if got is None:
        return []
    mask, west, south = got
    ring = trace_cells(mask, west=west, south=south, cell=cell, tolerance=tolerance)
    if not ring or not theta:
        return ring
    return [(float(x), float(y)) for x, y in rotate(np.asarray(ring), theta)]


# ------------------------------------------------------------------ alpha shapes


def alpha_shape(xy: Array, radius: float) -> Ring:
    """The outer boundary of the points' alpha shape at ``radius`` (the union of the Delaunay
    triangles whose circumradius is under it): of the boundary loops (walked with the shape on
    the left, taking the sharpest left turn where two parts meet at a point), the largest
    counter-clockwise one. Its corners are the boundary points themselves, in order. Holes
    are left out. Empty for fewer than 3 distinct points, points on one line, or no triangle
    under the radius."""
    from scipy.spatial import Delaunay, QhullError

    p = np.unique(np.asarray(xy, dtype=np.float64).reshape(-1, 2), axis=0)
    if len(p) < 3 or radius <= 0:
        return []
    try:
        tri = Delaunay(p)
    except QhullError:
        return []
    s = tri.simplices
    a, b, c = p[s[:, 0]], p[s[:, 1]], p[s[:, 2]]
    ab = np.hypot(*(b - a).T)
    bc = np.hypot(*(c - b).T)
    ca = np.hypot(*(a - c).T)
    cross = (b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]
    area2 = np.abs(cross)
    with np.errstate(divide="ignore", invalid="ignore"):
        circum = ab * bc * ca / (2.0 * area2)
    keep = (area2 > 1e-12) & (circum < radius)
    if not keep.any():
        return []
    s = s[keep]
    flip = cross[keep] < 0
    s[flip] = s[flip][:, [0, 2, 1]]  # every kept triangle counter-clockwise
    directed = np.concatenate([s[:, [0, 1]], s[:, [1, 2]], s[:, [2, 0]]])
    present = {(int(u), int(v)) for u, v in directed}
    out: dict[int, list[int]] = {}
    for u, v in present:
        if (v, u) not in present:
            out.setdefault(u, []).append(v)
    for ways in out.values():
        ways.sort()
    loops: list[list[int]] = []
    while out:
        start = min(out)
        loop = [start]
        here = start
        prev: int | None = None
        for _ in range(len(present) + 1):
            ways = out[here]
            if len(ways) == 1 or prev is None:
                nxt = ways[0]
            else:
                nxt = _sharpest_left(p, prev, here, ways)
            ways.remove(nxt)
            if not ways:
                del out[here]
            prev, here = here, nxt
            if here == start:
                break
            loop.append(here)
        loops += _split_at_repeats(loop)
    best: Ring = []
    best_area = 0.0
    for loop in loops:
        ring = [(float(p[k, 0]), float(p[k, 1])) for k in loop]
        area = signed_area(ring)
        if area > best_area:
            best, best_area = ring, area
    return best


def _split_at_repeats(loop: list[int]) -> list[list[int]]:
    """A closed walk that passes a vertex twice (the walk began at a point where two parts of
    the shape meet) cut into loops that pass each vertex once."""
    out: list[list[int]] = []
    stack: list[int] = []
    at: dict[int, int] = {}
    for v in loop:
        if v in at:
            k = at[v]
            sub = stack[k:]
            out.append(sub)
            for u in sub[1:]:
                del at[u]
            del stack[k + 1 :]
        else:
            at[v] = len(stack)
            stack.append(v)
    if len(stack) >= 3:
        out.append(stack)
    return [s for s in out if len(s) >= 3]


def _sharpest_left(p: Array, prev: int, here: int, ways: list[int]) -> int:
    hx, hy = p[here, 0] - p[prev, 0], p[here, 1] - p[prev, 1]

    def turn(v: int) -> float:
        dx, dy = p[v, 0] - p[here, 0], p[v, 1] - p[here, 1]
        return math.atan2(hx * dy - hy * dx, hx * dx + hy * dy)

    return max(ways, key=lambda v: (turn(v), -v))


# ------------------------------------------------------------------ the box


def min_area_rectangle(xy: Array) -> Ring:
    """The minimum-area rectangle around the points (rotating calipers over the convex hull's
    edges, Freeman and Shapira 1975), counter-clockwise. Empty for points on one line."""
    from scipy.spatial import ConvexHull, QhullError

    p = np.unique(np.asarray(xy, dtype=np.float64).reshape(-1, 2), axis=0)
    if len(p) < 3:
        return []
    try:
        hull = p[ConvexHull(p).vertices]
    except QhullError:
        return []
    best: tuple[float, Ring] | None = None
    for k in range(len(hull)):
        d = hull[(k + 1) % len(hull)] - hull[k]
        length = math.hypot(float(d[0]), float(d[1]))
        if length == 0:
            continue
        u = d / length
        v = np.array([-u[1], u[0]])
        a, b = hull @ u, hull @ v
        area = float((a.max() - a.min()) * (b.max() - b.min()))
        if best is None or area < best[0]:
            corners = [
                a.min() * u + b.min() * v,
                a.max() * u + b.min() * v,
                a.max() * u + b.max() * v,
                a.min() * u + b.max() * v,
            ]
            best = (area, ccw([(float(c[0]), float(c[1])) for c in corners]))
    return [] if best is None else best[1]


# ------------------------------------------------------------------ orthogonal regularization


def regularize(
    ring: Sequence[tuple[float, float]], theta: float, *, min_edge: float = MIN_EDGE_M
) -> Ring:
    """The ring with every edge on one of two perpendicular directions (``theta`` and
    ``theta + 90`` degrees), short edges merged (module docstring). The input ring comes back
    unchanged when the result is not a simple counter-clockwise ring of at least four
    corners (a fallback the harness counts)."""
    src = ccw(ring)
    if len(src) < 3:
        return []
    p = np.asarray(src, dtype=np.float64)
    origin = p.mean(axis=0)
    q = rotate(p - origin, -theta)  # the building's axes are now x and y
    # A line: axis (0: runs along x, at y = offset; 1: runs along y, at x = offset), offset,
    # weight (the length of input it stands for), and the input corner it ends at.
    lines: list[_Line] = []
    n = len(q)
    for k in range(n):
        a, b = q[k], q[(k + 1) % n]
        d = b - a
        length = math.hypot(float(d[0]), float(d[1]))
        if length == 0:
            continue
        axis = 0 if abs(d[0]) >= abs(d[1]) else 1
        mid = (a + b) / 2
        offset = float(mid[1]) if axis == 0 else float(mid[0])
        lines.append(_Line(axis, offset, length, (float(b[0]), float(b[1]))))
    lines = _merge_runs(lines, min_edge)
    while len(lines) > 4:
        corners = _corners(lines)
        if corners is None:
            break
        m = len(lines)
        lengths = [math.dist(corners[k], corners[(k + 1) % m]) for k in range(m)]
        k = int(np.argmin(lengths))
        if lengths[k] >= min_edge:
            break
        before, after = lines[(k - 1) % m], lines[(k + 1) % m]
        merged = _join(before, after)
        # The merged line takes the place of the three, in order.
        rest = [lines[(k + 2 + j) % m] for j in range(m - 3)]
        lines = _merge_runs([*rest, merged], min_edge)
    corners = _corners(lines) if len(lines) >= 4 else None
    if corners is None:
        return src
    out = [(float(x), float(y)) for x, y in rotate(np.asarray(corners), theta) + origin]
    return out if _valid(out) else src


class _Line(NamedTuple):
    """One line of :func:`regularize`: ``axis`` 0 runs along x at y = ``offset``, 1 along y at
    x = ``offset``; ``weight`` the input length it stands for; ``end`` the input corner it
    ends at."""

    axis: int
    offset: float
    weight: float
    end: tuple[float, float]


def _join(a: _Line, b: _Line) -> _Line:
    """Two lines on one axis as one: the offset weighted by what each stands for (equal
    weights where both stand for nothing), the second's end."""
    w = a.weight + b.weight
    offset = (a.offset * a.weight + b.offset * b.weight) / w if w > 0 else (a.offset + b.offset) / 2
    return _Line(a.axis, offset, w, b.end)


def _merge_runs(lines: list[_Line], min_edge: float) -> list[_Line]:
    """Neighbours on one axis merged (:func:`_join`) when their offsets are within
    ``min_edge``; farther apart, a perpendicular edge is put between them, through the input
    corner where the first ends (it stands for no input length)."""
    changed = True
    while changed and len(lines) > 1:
        changed = False
        m = len(lines)
        for k in range(m):
            a, b = lines[k], lines[(k + 1) % m]
            if a.axis != b.axis:
                continue
            if abs(a.offset - b.offset) < min_edge:
                merged = _join(a, b)
                if k + 1 < m:
                    lines = [*lines[:k], merged, *lines[k + 2 :]]
                else:
                    lines = [merged, *lines[1:-1]]
            else:
                axis = 1 - a.axis
                at = a.end[0] if axis == 1 else a.end[1]
                lines = [*lines[: k + 1], _Line(axis, at, 0.0, a.end), *lines[k + 1 :]]
            changed = True
            break
    return lines


def _corners(lines: list[_Line]) -> list[tuple[float, float]] | None:
    """The intersections of consecutive lines (each perpendicular to the next), or ``None``
    where two neighbours are parallel."""
    out: list[tuple[float, float]] = []
    for k in range(len(lines)):
        a, b = lines[k - 1], lines[k]
        if a.axis == b.axis:
            return None
        out.append((b.offset, a.offset) if a.axis == 0 else (a.offset, b.offset))
    return out


# ------------------------------------------------------------------ boundary line fitting


def _dp_keep(path: Array, tolerance: float) -> list[int]:
    """The indices Douglas-Peucker keeps on an open path."""
    keep = [False] * len(path)
    keep[0] = keep[-1] = True
    stack = [(0, len(path) - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo < 2:
            continue
        a, b = path[lo], path[hi]
        d = b - a
        length = math.hypot(float(d[0]), float(d[1]))
        rel = path[lo + 1 : hi] - a
        if length > 0:
            dist = np.abs(d[0] * rel[:, 1] - d[1] * rel[:, 0]) / length
        else:
            dist = np.hypot(rel[:, 0], rel[:, 1])
        at = int(np.argmax(dist))
        if float(dist[at]) > tolerance:
            keep[lo + 1 + at] = True
            stack += [(lo, lo + 1 + at), (lo + 1 + at, hi)]
    return [k for k, v in enumerate(keep) if v]


def _tls(points: Array) -> tuple[Array, Array]:
    """The total-least-squares line through the points: (a point on it, unit direction)."""
    centre = points.mean(axis=0)
    if len(points) < 2:
        return centre, np.array([1.0, 0.0])
    _, _, vt = np.linalg.svd(points - centre)
    return centre, vt[0]


def fit_lines(
    loop: Sequence[tuple[float, float]],
    *,
    tolerance: float = lidar.OUTLINE_TOLERANCE_M,
    merge_deg: float = MERGE_DEG,
    min_run: float = MIN_RUN_M,
) -> Ring:
    """Straight lines fitted to an ordered boundary (module docstring): Douglas-Peucker at
    ``tolerance`` splits the loop into runs, each run's points get a total-least-squares
    line, neighbouring lines within ``merge_deg`` are refitted as one, runs spanning less than
    ``min_run`` are dropped (shortest first, while more than three remain), and the corners
    are consecutive lines' intersections. Where the result is not a simple ring or a corner
    lies more than ``MAX_CORNER_OFF_M`` from the boundary, the Douglas-Peucker ring comes
    back (the boundary itself where that is not simple either)."""
    src = ccw(loop)
    if len(src) < 3:
        return []
    p = np.asarray(src, dtype=np.float64)
    far = int(np.argmax(np.hypot(*(p - p[0]).T)))
    first = _dp_keep(p[: far + 1], tolerance)
    closed = np.vstack([p[far:], p[:1]])
    second = [far + k for k in _dp_keep(closed, tolerance)]
    breaks = sorted(set(first + [k % len(p) for k in second]))
    simple: Ring = [src[k] for k in breaks]
    if len(breaks) < 3:
        return _fallback(simple, src)
    runs: list[list[int]] = []
    for k, start in enumerate(breaks):
        end = breaks[(k + 1) % len(breaks)]
        idx = (
            list(range(start, end + 1)) if end > start else [*range(start, len(p)), *range(end + 1)]
        )
        runs.append(idx)
    fits = [_tls(p[r]) for r in runs]
    cos_merge = math.cos(math.radians(merge_deg))
    merged = True
    while merged and len(runs) > 3:
        merged = False
        for k in range(len(runs)):
            j = (k + 1) % len(runs)
            if abs(float(fits[k][1] @ fits[j][1])) >= cos_merge:
                run = runs[k] + [i for i in runs[j] if i not in runs[k]]
                if j == 0:
                    runs = [run, *runs[1:k]]
                    fits = [_tls(p[run]), *fits[1:k]]
                else:
                    runs = [*runs[:k], run, *runs[j + 1 :]]
                    fits = [*fits[:k], _tls(p[run]), *fits[j + 1 :]]
                merged = True
                break
    while len(runs) > 3:
        spans = [math.dist(p[r[0]], p[r[-1]]) for r in runs]
        k = int(np.argmin(spans))
        if spans[k] >= min_run:
            break
        del runs[k]
        del fits[k]
    corners: Ring = []
    for k in range(len(fits)):
        (c1, d1), (c2, d2) = fits[k - 1], fits[k]
        den = float(d1[0] * d2[1] - d1[1] * d2[0])
        if abs(den) < 1e-9:
            return _fallback(simple, src)
        diff = c2 - c1
        t = float(diff[0] * d2[1] - diff[1] * d2[0]) / den
        x = c1 + t * d1
        corners.append((float(x[0]), float(x[1])))
    if _valid(corners):
        off = _distance_to_path(np.asarray(corners, dtype=np.float64), p)
        if float(off.max()) <= MAX_CORNER_OFF_M:
            return corners
    return _fallback(simple, src)


def _fallback(simple: Ring, src: Ring) -> Ring:
    """The Douglas-Peucker ring where it is simple, else the boundary itself, else nothing."""
    if _valid(simple):
        return simple
    return src if _valid(src) else []


def _distance_to_path(q: Array, ring: Array) -> Array:
    """Each point's distance to the closed ring's boundary."""
    a = ring
    d = np.roll(ring, -1, axis=0) - a
    dd = np.maximum((d * d).sum(axis=1), 1e-300)
    rel = q[:, None, :] - a[None, :, :]
    t = np.clip((rel * d[None, :, :]).sum(axis=2) / dd[None, :], 0.0, 1.0)
    foot = a[None, :, :] + t[:, :, None] * d[None, :, :]
    dist = np.hypot(q[:, None, 0] - foot[:, :, 0], q[:, None, 1] - foot[:, :, 1])
    return np.asarray(dist.min(axis=1), dtype=np.float64)
