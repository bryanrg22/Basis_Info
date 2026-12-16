"""Roof outlines from a building's lidar points: the candidates the outline harness compares
(:mod:`evals.outline_eval`). The default outline is :func:`basis.geo.lidar.trace_outline` then
:func:`basis.geo.lidar.simplify_ring` on the 0.5 m north-up cell mask (EVAL_REPORT 104.2),
which :func:`grid_outline` reproduces at ``theta=0``; with ``GEO_LIDAR_OUTLINE=alpha`` the lidar
summary and the shell draw :func:`alpha_shape` instead (:func:`basis.geo.lidar.alpha_ring`,
EVAL_REPORT 129.2), and with ``GEO_LIDAR_OUTLINE=fitted`` :func:`fitted_outline`
(:func:`basis.geo.lidar.fitted_ring`, EVAL_REPORT 139). The other candidates are called by the
harnesses only (:mod:`evals.outline_eval`, :mod:`evals.outline_shape`).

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
* *The fitted outline* (:func:`fitted_outline`, :func:`fit_square`; EVAL_REPORT 139): the
  two-step practice of the production tools (a raster outline, then regularization: Esri's
  Regularize Building Footprint on a classified raster, with a tolerance of one to two cells)
  with each line's position taken from the points, as the constrained least-squares papers do
  (Sampath and Shan 2007; Zhang, Yan and Chen 2006, who square the edges near the dominant
  direction and leave a long oblique edge alone). The cells' traced boundary says which edges
  there are (it is one connected, hole-filled building, where an alpha shape breaks up on a
  striped scan); its Douglas-Peucker runs are each a line in the building's direction or its
  perpendicular (:func:`boundary_direction`: chords along the boundary, since the stair
  steps of a turned building all point north or east; then turned up to ``TURN_DEG`` to lie
  straightest on the roof's points), a run of ``FREE_MIN_M`` or more that is over
  ``SNAP_DEG`` off keeping its own direction; and each line is placed on the median of the
  outermost roof point of every metre beside it (:class:`_Edge`), not on the cells, whose
  edge is anywhere up to a cell outside the last point. Lines closer than ``MIN_EDGE_M`` are
  one line, and the corners are the lines' intersections. Known limits (section 139.7): a jog
  of 1 to 1.5 m is drawn in one read of the points and not in another; a half-round end is
  drawn as steps; nothing is recovered that the cells do not hold.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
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
# A fitted line within this of the building's direction (or its perpendicular) is turned to
# it; one farther off keeps its own direction (EVAL_REPORT 139).
SNAP_DEG: Final = 20.0
# Runs shorter than this are dropped before the lines are intersected (Albers, Kada and
# Wichmann 2016 drop segments under 1.5 m).
MIN_RUN_M: Final = 1.5
# A fitted corner farther than this from the boundary it was fitted to is two nearly parallel
# lines meeting far off (found on a real roof: a corner 30 m out); the fit is not used.
MAX_CORNER_OFF_M: Final = 2.0
# How far the building's direction may be turned to lie straight on the roof's own points.
TURN_DEG: Final = 5.0
# The chord along the boundary that votes for the building's direction.
CHORD_M: Final = 3.0
# In the fitted outline a run shorter than this is squared whatever its own direction: the
# closing of the cells fills an inside corner of a turned building with up to 1.5 m of
# diagonal, and a run that takes it in reads as 3 m of wall at 45 degrees. Of the 14 oblique
# edges in 33 county outlines one is between 3 and 5 m long (EVAL_REPORT 139.4).
FREE_MIN_M: Final = 5.0
# An opening that leaves less than this share of the cells is not used (:func:`opened`).
OPEN_KEEPS: Final = 0.5
# The percentiles of a run's roof points across its line that give the roof's edge, and the
# fewest points they are taken from (:class:`_Edge`).
EDGE_LOW: Final = 0.10
EDGE_HIGH: Final = 0.40
EDGE_MIN_POINTS: Final = 8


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
    return direction_of(np.arctan2(d[keep, 1], d[keep, 0]), length[keep])


def direction_of(angles: Array, weights: Array) -> float:
    """:func:`dominant_direction` of lines given as their angles (radians, any turn) and
    weights (their lengths): the same search and refinement. 0 without a line."""
    angle = np.mod(np.asarray(angles, dtype=np.float64), math.pi / 2)
    w = np.asarray(weights, dtype=np.float64)
    if angle.size == 0 or not bool((w > 0).any()):
        return 0.0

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


# ------------------------------------------------------------------ fitted and squared lines


def grow(ring: Sequence[tuple[float, float]], d: float) -> Ring:
    """The counter-clockwise ring with every edge moved ``d`` metres outward and the corners
    mitred (inward for a negative ``d``); empty where an edge would turn round or the result
    is not a simple ring (:func:`basis.geo.shell.offset_inward_mitre`)."""
    from basis.geo import shell

    moved = shell.offset_inward_mitre(ccw(ring), -d)
    return [] if moved is None else moved


class _Fit(NamedTuple):
    """One line of :func:`fit_square`. ``axis`` 0 to 3: the line runs along the building's
    direction turned by ``axis`` quarter turns; ``None``: a free line at its own ``angle``.
    ``offset`` is ``n . p`` for the points on it, ``n`` the left normal of its direction (the
    roof is on the left). ``points`` are the boundary points it was fitted to (none: a
    connector between two parallel lines); ``end`` is the boundary point its run ends at."""

    axis: int | None
    angle: float
    offset: float
    points: tuple[int, ...]
    end: int


def _normal(angle: float) -> Array:
    return np.array([-math.sin(angle), math.cos(angle)])


class _Edge:
    """Where a line sits across its direction.

    On the boundary points of its run (their mean), or, when the roof's own points are given,
    on their outer edge beside that run. Each roof point within ``reach`` of the boundary
    belongs to the run of the boundary point nearest it. ``how`` says how a run's points give
    the edge:

    * ``quantile``: the points' positions across the line fill a band from the edge inward, so
      the 10th and 40th percentiles of them, taken out to the 0th, are the edge (for points
      spread evenly from an edge ``E``, the share ``a`` of them lies within ``a`` of the
      band's depth, so ``E = q10 - (q40 - q10) / 3``). A few points beyond the edge (a branch
      read as roof) move a percentile by their share of the band and no further, and the
      roof's own density sets the scale, so a sparse scan needs no correction a dense one does
      not. Under ``EDGE_MIN_POINTS`` points the outermost points are used.
    * ``outermost``: the points binned every ``bin_m`` along the line, each bin's outermost
      point, the median of those.

    The line is then moved ``out`` metres outward. A run with no roof point beside it sits on
    its boundary points."""

    def __init__(
        self,
        p: Array,
        roof: Array | None,
        *,
        reach: float,
        bin_m: float,
        out: float,
        how: str = "outermost",
    ) -> None:
        self.p = p
        self.roof = roof
        self.bin_m = bin_m
        self.out = out
        self.how = how
        self.nearest: NDArray[np.int64] = np.zeros(0, dtype=np.int64)
        if roof is not None and len(roof):
            from scipy.spatial import cKDTree

            dist, nearest = cKDTree(p).query(roof, distance_upper_bound=reach)
            self.nearest = np.where(np.isfinite(dist), nearest, -1).astype(np.int64)

    def beside(self, idx: Sequence[int]) -> Array:
        """The roof points that belong to the boundary points ``idx``."""
        if self.roof is None or not len(self.nearest) or not len(idx):
            return np.zeros((0, 2))
        mine = self.roof[np.isin(self.nearest, np.asarray(idx, dtype=np.int64))]
        return np.asarray(mine, dtype=np.float64)

    def outermost(self, idx: Sequence[int], angle: float) -> Array:
        """The outermost roof point of each bin along the line beside the boundary points
        ``idx`` (empty without roof points)."""
        mine = self.beside(idx)
        if not len(mine):
            return mine
        way = np.array([math.cos(angle), math.sin(angle)])
        # Bins are counted from the run's first boundary point, so the same roof moved (the
        # datum shift) is read from the same points.
        along = (mine - self.p[idx[0]]) @ way
        across = mine @ _normal(angle)
        bins = np.floor(along / self.bin_m).astype(np.int64)
        order = np.lexsort((across, bins))
        first = np.concatenate([[True], np.diff(bins[order]) != 0])
        return np.asarray(mine[order][first], dtype=np.float64)

    def offset(self, idx: Sequence[int], angle: float) -> float:
        normal = _normal(angle)
        mine = self.beside(idx)
        if self.how == "quantile" and len(mine) >= EDGE_MIN_POINTS:
            low, high = np.percentile(mine @ normal, [100 * EDGE_LOW, 100 * EDGE_HIGH])
            return float(low - (high - low) * EDGE_LOW / (EDGE_HIGH - EDGE_LOW)) - self.out
        outer = self.outermost(idx, angle)
        if len(outer):
            return float(np.median(outer @ normal)) - self.out
        return float((self.p[list(idx)] @ normal).mean())


def _fit_run(
    edge: _Edge, idx: Sequence[int], theta: float, snap: float, free_min: float = 0.0
) -> _Fit | None:
    """The line of one run of boundary points: its total-least-squares direction (the chord's
    for two points), pointed the way the boundary runs, snapped to the nearest quarter turn of
    ``theta`` when within ``snap`` radians of it, or when the run is shorter than ``free_min``
    (a short run's direction is a guess: Zhang, Yan and Chen leave only long oblique edges
    alone); its position :class:`_Edge`'s. ``None`` for a run with no length."""
    pts = edge.p[list(idx)]
    chord = pts[-1] - pts[0]
    if len(pts) >= 3:
        _, direction = _tls(pts)
        if float(direction @ chord) < 0:
            direction = -direction
    else:
        direction = chord
    length = float(np.hypot(direction[0], direction[1]))
    if length == 0:
        return None
    angle = math.atan2(float(direction[1]), float(direction[0]))
    turns = (angle - theta) / (math.pi / 2)
    nearest = round(turns)
    axis: int | None = None
    reach = float(np.ptp(pts @ (direction / length)))
    if abs(turns - nearest) * (math.pi / 2) <= snap or reach < free_min:
        axis = nearest % 4
        angle = theta + axis * math.pi / 2
    return _Fit(axis, angle, edge.offset(idx, angle), tuple(idx), idx[-1])


def _refit(edge: _Edge, a: _Fit, b: _Fit, theta: float, snap: float, free_min: float = 0.0) -> _Fit:
    """Two neighbouring lines as one, fitted to both runs' points (a connector has none and
    takes the other's line)."""
    points = (*a.points, *(k for k in b.points if k not in a.points))
    if a.axis is not None and a.axis == b.axis:
        if not points:
            return _Fit(a.axis, a.angle, (a.offset + b.offset) / 2, (), b.end)
        return _Fit(a.axis, a.angle, edge.offset(points, a.angle), points, b.end)
    got = _fit_run(edge, points, theta, snap, free_min) if len(points) >= 2 else None
    return a._replace(end=b.end) if got is None else got._replace(end=b.end)


def _meet(a: _Fit, b: _Fit) -> tuple[float, float] | None:
    """Where two lines cross; ``None`` for parallel lines."""
    na, nb = _normal(a.angle), _normal(b.angle)
    den = float(na[0] * nb[1] - na[1] * nb[0])
    if abs(den) < 1e-9:
        return None
    x = (a.offset * nb[1] - b.offset * na[1]) / den
    y = (na[0] * b.offset - nb[0] * a.offset) / den
    return float(x), float(y)


def _fit_corners(lines: Sequence[_Fit]) -> list[tuple[float, float]] | None:
    out: list[tuple[float, float]] = []
    for k in range(len(lines)):
        at = _meet(lines[k - 1], lines[k])
        if at is None:
            return None
        out.append(at)
    return out


def _same_way(a: _Fit, b: _Fit, merge: float) -> bool:
    """Whether two lines run the same way: one snapped axis, or two free lines within
    ``merge`` radians of each other."""
    if a.axis is not None or b.axis is not None:
        return a.axis is not None and a.axis == b.axis
    turn = math.remainder(a.angle - b.angle, 2 * math.pi)
    return abs(turn) <= merge


def _opposed(a: _Fit, b: _Fit) -> bool:
    """Two snapped lines that run opposite ways (the boundary doubles back)."""
    return a.axis is not None and b.axis is not None and (a.axis - b.axis) % 4 == 2


def _span(p: Array, line: _Fit) -> float:
    """How far a line's boundary points reach along it (nothing for a connector)."""
    if len(line.points) < 2:
        return 0.0
    along = p[list(line.points)] @ np.array([math.cos(line.angle), math.sin(line.angle)])
    return float(along.max() - along.min())


def _runs(p: Array, tolerance: float) -> list[list[int]]:
    """The closed boundary split into straight runs by Douglas-Peucker (each run's indexes,
    its two ends included; neighbouring runs share an end)."""
    n = len(p)
    far = int(np.argmax(np.hypot(*(p - p[0]).T)))
    first = _dp_keep(p[: far + 1], tolerance)
    second = [far + k for k in _dp_keep(np.vstack([p[far:], p[:1]]), tolerance)]
    breaks = sorted(set(first + [k % n for k in second]))
    if len(breaks) < 3:
        return []
    runs: list[list[int]] = []
    for k, start in enumerate(breaks):
        end = breaks[(k + 1) % len(breaks)]
        runs.append(
            list(range(start, end + 1)) if end > start else [*range(start, n), *range(end + 1)]
        )
    return runs


def boundary_direction(loop: Array | Sequence[tuple[float, float]], span: float = CHORD_M) -> float:
    """The building's direction from its boundary: :func:`direction_of` on the chord from
    every boundary point to the one ``span`` metres further along (each chord weighted by
    its length). Every stretch of the boundary votes, so the answer does not hang on where a
    simplification happened to split it: across copies of 145 houses with 1 % of the points
    left out it turned over 10 degrees on none, against 6 for the direction of the
    simplified runs (EVAL_REPORT 139)."""
    p = np.asarray(loop, dtype=np.float64)
    if len(p) < 3:
        return 0.0
    step = np.hypot(*(np.roll(p, -1, axis=0) - p).T)
    along = np.concatenate([[0.0], np.cumsum(step)])
    total = float(along[-1])
    if total <= 0:
        return 0.0
    reach = min(span, total / 4)
    ahead = np.searchsorted(along, (along[:-1] + reach) % total, side="left") % len(p)
    d = p[ahead] - p
    length = np.hypot(d[:, 0], d[:, 1])
    keep = length > 0
    if not keep.any():
        return 0.0
    return direction_of(np.arctan2(d[keep, 1], d[keep, 0]), length[keep])


def _squarest(edge: _Edge, runs: Sequence[Sequence[int]], theta: float, snap: float) -> float:
    """The building's direction refined on the roof's own points: the turn within
    ``TURN_DEG`` of ``theta`` at which the outermost points beside the runs that would be
    snapped lie straightest on lines along it and across it (the sum of their distances from
    each run's own line: Sampath and Shan's fit with every slope equal or perpendicular, on
    absolute distances so a stray point counts once). ``theta`` itself without roof points."""
    held: list[tuple[int, Array]] = []
    for idx in runs:
        fit = _fit_run(edge, idx, theta, snap)
        if fit is None or fit.axis is None:
            continue
        outer = edge.outermost(idx, fit.angle)
        if len(outer) >= 3:
            held.append((fit.axis, outer))
    if not held:
        return theta

    def cost(t: float) -> float:
        total = 0.0
        for axis, outer in held:
            across = outer @ _normal(t + axis * math.pi / 2)
            total += float(np.abs(across - np.median(across)).sum())
        return total

    best = theta
    for span, step in ((TURN_DEG, 0.5), (0.5, 0.1)):
        tries = best + np.radians(np.arange(-span, span + step / 2, step))
        best = float(tries[int(np.argmin([cost(float(t)) for t in tries]))])
    return best


def fit_square(
    loop: Sequence[tuple[float, float]],
    theta: float | None = None,
    *,
    roof: Array | None = None,
    reach: float = 2 * lidar.CELL_M,
    bin_m: float = 1.0,
    out: float = 0.0,
    how: str = "outermost",
    tolerance: float = lidar.OUTLINE_TOLERANCE_M,
    snap_deg: float = SNAP_DEG,
    min_edge: float = MIN_EDGE_M,
    merge_deg: float = MERGE_DEG,
    refine: bool = True,
    free_min: float = 0.0,
    why: list[str] | None = None,
) -> Ring:
    """Straight lines fitted to an ordered boundary and squared to the building's direction
    (EVAL_REPORT 139; the constrained fit of Sampath and Shan 2007, with CGAL's contour
    regularization's rule that only an edge near a principal direction is turned to it).

    1. Douglas-Peucker at ``tolerance`` splits the loop into straight runs.
    2. Each run gets a line: its direction the total-least-squares direction of its points,
       turned to the building's direction ``theta`` or its perpendicular when within
       ``snap_deg`` of one or the run is shorter than ``free_min``, and kept as it is
       otherwise (an angled wing, a bay). ``theta`` is
       the boundary's own direction when not given (:func:`boundary_direction`), refined on
       the roof points where they are given.
    3. Its position: the mean of its run's points across it, so the line rests on every point
       of the run and not on the two the simplification kept. With ``roof`` (the roof's own
       points, where ``loop`` is the boundary of their cells) the line sits on the outer edge
       of the roof points beside its run instead, moved ``out`` metres outward
       (:class:`_Edge`): the cells say which edges the roof has, the points say where each is.
    4. Neighbouring lines that run the same way are one line when their positions are within
       ``min_edge`` (free lines: within ``merge_deg``), and are joined by a perpendicular
       step through the boundary point between them otherwise. Where the boundary doubles
       back within ``min_edge`` (a spike or a slit thinner than an edge may be short), the
       shorter of the two lines is taken out.
    5. The shortest edge under ``min_edge`` is taken out and its neighbours meet, until none
       is left or four lines remain.
    6. The corners are consecutive lines' crossings.

    Empty where no such ring can be drawn (fewer than four boundary points, lines left
    parallel, a result that is not a simple counter-clockwise ring, a corner more than
    ``MAX_CORNER_OFF_M`` from the boundary): the caller keeps the outline it had, and ``why``,
    when given, is handed the reason."""

    def no(reason: str) -> Ring:
        if why is not None:
            why.append(reason)
        return []

    src = ccw(loop)
    if len(src) < 4:
        return no("fewer than four boundary points")
    p = np.asarray(src, dtype=np.float64)
    runs = _runs(p, tolerance)
    if not runs:
        return no("fewer than three straight runs")
    snap = math.radians(snap_deg)
    merge = math.radians(merge_deg)
    edge = _Edge(p, roof, reach=reach, bin_m=bin_m, out=out, how=how)
    if theta is None:
        theta = boundary_direction(p)
        if refine:
            theta = _squarest(edge, runs, theta, snap)
    lines = [f for f in (_fit_run(edge, r, theta, snap, free_min) for r in runs) if f is not None]
    for _ in range(8 * len(lines) + 8):
        if len(lines) < 3:
            return no("fewer than three lines left")
        m = len(lines)
        changed = False
        for k in range(m):
            a, b = lines[k], lines[(k + 1) % m]
            step: _Fit | None = None
            if _same_way(a, b, merge):
                if a.axis is None or abs(a.offset - b.offset) < min_edge:
                    one = _refit(edge, a, b, theta, snap, free_min)
                    lines = [*lines[:k], one, *lines[k + 2 :]] if k + 1 < m else [one, *lines[1:-1]]
                    changed = True
                    break
                left = b.offset > a.offset
                step_axis = (a.axis + (1 if left else -1)) % 4
            elif _opposed(a, b):
                assert a.axis is not None
                if abs(a.offset + b.offset) < min_edge:
                    # The boundary doubles back under ``min_edge`` away (a spike, a slit): the
                    # shorter of the two goes, and the longer meets what came after it.
                    drop = k if _span(p, a) < _span(p, b) else (k + 1) % m
                    del lines[drop]
                    changed = True
                    break
                # b's line lies to a's left when its points are on the side a's normal points.
                step_axis = (a.axis + (1 if -b.offset > a.offset else -1)) % 4
            else:
                continue
            angle = theta + step_axis * math.pi / 2
            step = _Fit(step_axis, angle, float(p[a.end] @ _normal(angle)), (), a.end)
            lines = [*lines[: k + 1], step, *lines[k + 1 :]]
            changed = True
            break
        if changed:
            continue
        if len(lines) <= 4:
            break
        corners = _fit_corners(lines)
        if corners is None:
            return no("neighbouring lines left parallel")
        m = len(lines)
        lengths = [math.dist(corners[k], corners[(k + 1) % m]) for k in range(m)]
        k = int(np.argmin(lengths))
        if lengths[k] >= min_edge:
            break
        del lines[k]
    else:
        return no("the lines did not settle")
    corners = _fit_corners(lines) if len(lines) >= 3 else None
    if corners is None:
        return no("neighbouring lines left parallel")
    if not _valid(corners):
        return no("the lines' ring crosses itself or turns the wrong way")
    off = _distance_to_path(np.asarray(corners, dtype=np.float64), p)
    if float(off.max()) > MAX_CORNER_OFF_M:
        return no("a corner far from the boundary")
    return corners


def densify(ring: Sequence[tuple[float, float]], step: float) -> Ring:
    """The ring with a point at least every ``step`` metres along each edge, the corners
    kept (a cell trace has only its corners; a line is fitted to points along it)."""
    out: Ring = []
    n = len(ring)
    for k in range(n):
        (x0, y0), (x1, y1) = ring[k], ring[(k + 1) % n]
        pieces = max(1, math.ceil(math.hypot(x1 - x0, y1 - y0) / step))
        out.extend(
            (x0 + (x1 - x0) * t / pieces, y0 + (y1 - y0) * t / pieces) for t in range(pieces)
        )
    return out


def opened(mask: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """The cell mask without what is narrower than three cells (a morphological opening with a
    3 x 3 square: a branch read as roof, a strip one or two cells wide), hole-filled, its
    largest part kept. The mask itself where that is less than ``OPEN_KEEPS`` of it (a
    building that narrow all over)."""
    from scipy import ndimage

    grid = ndimage.binary_opening(mask, structure=np.ones((3, 3)))
    grid = ndimage.binary_fill_holes(grid)
    labels, count = ndimage.label(grid)
    if count == 0:
        return mask
    sizes = ndimage.sum(grid, labels, range(1, count + 1))
    kept: NDArray[np.bool_] = labels == (int(np.argmax(sizes)) + 1)
    return kept if kept.sum() >= OPEN_KEEPS * mask.sum() else mask


def fitted_outline(
    mask: NDArray[np.bool_],
    roof: Array,
    *,
    west: float,
    south: float,
    cell: float,
    out: float = 0.0,
    open_cells: bool = False,
    step: float = 0.25,
    reach: float | None = None,
    bin_m: float = 1.0,
    how: str = "outermost",
    tolerance: float = lidar.OUTLINE_TOLERANCE_M,
    snap_deg: float = SNAP_DEG,
    min_edge: float = MIN_EDGE_M,
    merge_deg: float = MERGE_DEG,
    refine: bool = True,
    free_min: float = FREE_MIN_M,
    why: list[str] | None = None,
) -> Ring:
    """The fitted outline of a building's cells and roof points (EVAL_REPORT 139): the cells'
    boundary (:func:`opened` first with ``open_cells``) says which edges the roof has, and
    :func:`fit_square` puts a squared line for each on the outer edge of the roof points
    beside it (those within ``reach``, two cells by default), ``out`` metres outward. Empty
    where no such ring can be drawn."""
    cells = opened(mask) if open_cells else mask
    corners = lidar.trace_outline(cells)
    if len(corners) < 4:
        if why is not None:
            why.append("fewer than four boundary points")
        return []
    loop = densify([(west + i * cell, south + j * cell) for i, j in corners], step)
    return fit_square(
        loop,
        roof=np.asarray(roof, dtype=np.float64).reshape(-1, 2),
        reach=2 * cell if reach is None else reach,
        bin_m=bin_m,
        out=out,
        how=how,
        tolerance=tolerance,
        snap_deg=snap_deg,
        min_edge=min_edge,
        merge_deg=merge_deg,
        refine=refine,
        free_min=free_min,
        why=why,
    )


# ------------------------------------------------------------------ the squared outline

#: The fewest roof points a squared outline is drawn from (EVAL_REPORT 172): under this the
#: caller keeps the cells' outline.
SQUARED_MIN_POINTS: Final = 30
#: How far outward each squared line is moved from the outermost roof points, in point
#: spacings: the last return sits on average half a spacing inside the roof's edge on a scan
#: in rows (EVAL_REPORT 172).
SQUARED_OUT: Final = 0.5
#: The shortest edge a squared outline keeps, in metres and in point spacings (the larger
#: holds): a step shallower than about two and a half spacings is not resolved by the scan.
SQUARED_MIN_EDGE_M: Final = 1.0
SQUARED_MIN_EDGE_SPACINGS: Final = 2.5
#: The cells the roof points are binned on along the building: the shell's 0.5 m, or this many
#: point spacings where the scan is sparser (so a cell still holds a point or two).
SQUARED_CELL_SPACINGS: Final = 1.25
#: The most the squared ring may differ from the building's own cells, as the area between
#: them over the ring's perimeter (a mean width, metres): over it the ring is not the cells'
#: building (EVAL_REPORT 172) and the caller keeps the cells' outline.
SQUARED_MAX_MISFIT_M: Final = 1.0
#: A second piece of the cells laid along the building larger than this share of the first
#: means two buildings the squared outline will not join: it is refused.
SQUARED_SECOND_PIECE: Final = 0.05
#: Roof points this far inside a line, and not past its ends, place it.
SQUARED_REACH_M: Final = 1.0
#: A staircase: this many short edges in a row whose corners turn left and right in turn
#: (a wall off the building's two directions drawn in steps): refused, the caller keeps the
#: cells' outline. On 168 coverage houses the run is 4 or under on 159 and 8 or over on
#: two (a block of buildings and one on a lean); a 45-degree wing at 6 points a square metre
#: gives 8 to 9 (EVAL_REPORT 172).
SQUARED_STAIR_EDGES: Final = 8
#: An edge under this is short enough to be a step of a stair.
SQUARED_STAIR_M: Final = 4.0


def stair_run(ring: Sequence[tuple[float, float]], short: float = SQUARED_STAIR_M) -> int:
    """The most edges under ``short`` in a row whose corners between them turn left and right
    in turn (a run of one short edge is 1; the ring's own corners count once round)."""
    m = len(ring)
    if m < 4:
        return 0
    p = np.asarray(ring, dtype=np.float64)
    d = np.roll(p, -1, axis=0) - p  # edge k runs from corner k to corner k + 1
    is_short = np.hypot(d[:, 0], d[:, 1]) < short
    turn = np.sign(np.roll(d, 1, axis=0)[:, 0] * d[:, 1] - np.roll(d, 1, axis=0)[:, 1] * d[:, 0])
    if is_short.all():
        return m
    best = run = 0
    start = int(np.argmin(is_short))  # a long edge: no run is cut by where the loop starts
    for k in range(1, m + 1):
        e = (start + k) % m
        if not is_short[e]:
            run = 0
        elif run and turn[e] != -turn[(e - 1) % m]:
            run = 1
        else:
            run += 1
        best = max(best, run)
    return best


def _pieces(q: Array, size: float) -> list[tuple[NDArray[np.bool_], float, float]]:
    """The points binned on ``size`` cells (as :func:`cell_mask`: closed once with a 3 x 3
    square, hole-filled), each connected piece larger than :data:`SQUARED_SECOND_PIECE` of
    the largest, largest first, with the west and south edges of the first cell."""
    from scipy import ndimage

    if len(q) == 0:
        return []
    west = float(np.floor(q[:, 0].min() / size) * size - 2 * size)
    south = float(np.floor(q[:, 1].min() / size) * size - 2 * size)
    i = ((q[:, 0] - west) / size).astype(np.int64)
    j = ((q[:, 1] - south) / size).astype(np.int64)
    grid = np.zeros((int(i.max()) + 3, int(j.max()) + 3), dtype=bool)
    grid[i, j] = True
    grid = ndimage.binary_closing(grid, structure=np.ones((3, 3)), border_value=0)
    grid = ndimage.binary_fill_holes(grid)
    labels, count = ndimage.label(grid)
    if count == 0:
        return []
    sizes = np.asarray(ndimage.sum(grid, labels, range(1, count + 1)), dtype=np.float64)
    order = np.argsort(-sizes, kind="stable")
    keep = [int(k) for k in order if sizes[k] >= SQUARED_SECOND_PIECE * sizes[order[0]]]
    return [(labels == (k + 1), west, south) for k in keep]


class _Side(NamedTuple):
    """One edge of :func:`squared_outline` in the building's own frame: ``way`` 0 to 3 is the
    direction it runs (+x, +y, -x, -y; counter-clockwise, the roof on its left) and ``at``
    the coordinate across it (y for ways 0 and 2, x for 1 and 3)."""

    way: int
    at: float


_ALONG: Final = (
    np.array([1.0, 0.0]),
    np.array([0.0, 1.0]),
    np.array([-1.0, 0.0]),
    np.array([0.0, -1.0]),
)


def _out_of(way: int) -> Array:
    """The outward normal of a side running ``way`` (the roof on the left)."""
    t = _ALONG[way]
    return np.array([t[1], -t[0]])


def _side_corners(sides: Sequence[_Side]) -> Array:
    """Corner k is where side k-1 meets side k (consecutive sides are perpendicular)."""
    out = np.zeros((len(sides), 2))
    for k, b in enumerate(sides):
        a = sides[k - 1]
        out[k] = (b.at, a.at) if a.way % 2 == 0 else (a.at, b.at)
    return out


def _signed_lengths(sides: Sequence[_Side], c: Array) -> Array:
    """Each side's length measured the way it runs (negative: it was turned round)."""
    m = len(sides)
    return np.array([float((c[(k + 1) % m] - c[k]) @ _ALONG[s.way]) for k, s in enumerate(sides)])


def _place(
    q: Array, side: _Side, start: Array, end: Array, *, out: float, reach: float, bin_m: float
) -> float | None:
    """Where the roof's edge is across one side: the roof points beside it (within ``reach``
    inside the line, and between its ends less a quarter of its length up to half a metre),
    cut into ``bin_m`` bins along it, the outermost point of each bin, their median, moved
    ``out`` metres outward. ``None`` where fewer than two bins hold a point."""
    t, n = _ALONG[side.way], _out_of(side.way)
    lo, hi = float(start @ t), float(end @ t)
    if hi - lo < 1.0:
        return None
    margin = min(0.5, (hi - lo) / 4)
    along, across = q @ t, q @ n
    line = float(start @ n)
    mine = (along > lo + margin) & (along < hi - margin)
    mine &= (across > line - reach) & (across < line + reach)
    if int(mine.sum()) < 3:
        return None
    bins = np.floor((along[mine] - lo) / bin_m).astype(np.int64)
    a = across[mine]
    order = np.lexsort((-a, bins))
    first = np.concatenate([[True], np.diff(bins[order]) != 0])
    outer = a[order][first]
    if len(outer) < 2:
        return None
    edge = float(np.median(outer)) + out
    # Back from "outward" to the side's own coordinate.
    return edge * float(n[1] if side.way % 2 == 0 else n[0])


def _replace_at(sides: list[_Side], drop: Sequence[int], put: _Side | None, at: int) -> list[_Side]:
    """``sides`` without the indexes ``drop`` (taken modulo the length), with ``put`` where
    the first of them was."""
    m = len(sides)
    gone = {d % m for d in drop}
    out: list[_Side] = []
    for k in range(m):
        if k == at % m and put is not None:
            out.append(put)
        if k not in gone:
            out.append(sides[k])
    return out


def _settle(
    sides: list[_Side], min_edge: float, refit: Callable[[list[_Side]], list[_Side]]
) -> list[_Side] | None:
    """The sides with every edge under ``min_edge`` taken out, shortest first (a side turned
    round counts as shortest): a step between two sides running the same way joins them (the
    joined line placed again on the points); the cap of a finger or a notch goes with the
    finger's shorter side. ``None`` where the sides do not settle."""
    for _ in range(4 * len(sides) + 4):
        if len(sides) <= 4:
            return sides
        c = _side_corners(sides)
        length = _signed_lengths(sides, c)
        k = int(np.argmin(length))
        if length[k] >= min_edge:
            return sides
        m = len(sides)
        a, b = sides[(k - 1) % m], sides[(k + 1) % m]
        if a.way == b.way:
            # A step: the two sides become one, at the length-weighted mean until it is placed.
            la, lb = max(length[(k - 1) % m], 0.0), max(length[(k + 1) % m], 0.0)
            w = la + lb
            at = (a.at * la + b.at * lb) / w if w > 0 else (a.at + b.at) / 2
            sides = _replace_at(sides, [k - 1, k, k + 1], _Side(a.way, at), (k - 1) % m)
        else:
            # A finger or a notch: its cap and its shorter side go.
            short = (k - 1) if length[(k - 1) % m] <= length[(k + 1) % m] else (k + 1)
            sides = _replace_at(sides, [short, k], None, 0)
        sides = refit(sides)
    return None


def squared_outline(
    mask: NDArray[np.bool_],
    roof: Array,
    *,
    west: float,
    south: float,
    cell: float,
    out: float = SQUARED_OUT,
    min_edge: float = SQUARED_MIN_EDGE_M,
    min_edge_spacings: float = SQUARED_MIN_EDGE_SPACINGS,
    cell_spacings: float = SQUARED_CELL_SPACINGS,
    reach: float = SQUARED_REACH_M,
    bin_m: float = 1.0,
    max_misfit: float = SQUARED_MAX_MISFIT_M,
    min_points: int = SQUARED_MIN_POINTS,
    stairs: int = SQUARED_STAIR_EDGES,
    theta: float | None = None,
    why: list[str] | None = None,
) -> Ring:
    """The squared roof outline (EVAL_REPORT 172): straight edges on the building's two
    directions, only the corners the roof's points hold, each edge on the roof's edge.

    1. **The building's direction** is the fitted outline's (EVAL_REPORT 139.4): chords 3 m
       long along the cells' boundary (Zhang, Yan and Chen 2006's search), turned up to 5
       degrees to where the outermost roof points lie straightest.
    2. **The roof points are binned on cells laid along that direction** (the shell's 0.5 m,
       or ``cell_spacings`` point spacings on a sparser scan; closed and hole-filled as
       :func:`cell_mask`), so a turned wall is one straight run of cells rather than a
       staircase (Esri's raster-then-regularize practice, on a raster turned to the
       building). The cells' boundary is then all right angles. Cells in two pieces are two
       buildings: refused.
    3. **The steps and notches of the scan go first, on the cells**: every edge of one cell
       (under one and a half cells) is taken out, shortest first: a step joins the two sides
       it separates; a finger or notch one cell wide loses its cap and its shorter side. What
       is left are the
       rectangles the roof is made of, as the recursive minimum bounding rectangle reads them
       (Kwak and Habib 2014), without its assumption that only rectangles are subtracted.
    4. **Each edge is placed on the points** (:func:`_place`): the median of the outermost
       roof point of every metre beside it, moved ``out`` point spacings outward (the last
       return of a scan sits up to a spacing inside the roof's edge: Sampath and Shan 2007
       give one spacing as the largest offset; the fitted outline left this out and read the
       roof about a quarter of a metre small all round, EVAL_REPORT 139.5).
    5. **Then every edge under ``min_edge`` metres or ``min_edge_spacings`` point spacings
       (the larger) is taken out** the same way on the placed sides, the joined side placed
       again, until none is left or four remain.
    6. **It is checked**: a simple counter-clockwise ring that lies on the building's own
       cells (the area between them over the ring's perimeter at most ``max_misfit``), with
       no staircase of ``stairs`` short edges turning left and right in turn (a wall at an
       angle to the building's directions, which a squared outline can only draw in steps).
       Otherwise (and with fewer than ``min_points`` roof points) nothing is drawn and
       ``why`` is told why: the caller keeps the cells' outline.

    Pure and deterministic; the ring in the cells' metres (east, north), counter-clockwise."""
    from basis.geo.shell import points_in_ring, ring_perimeter

    def no(reason: str) -> Ring:
        if why is not None:
            why.append(reason)
        return []

    xy = np.asarray(roof, dtype=np.float64).reshape(-1, 2)
    if len(xy) < min_points:
        return no(f"fewer than {min_points} roof points")
    if int(mask.sum()) == 0:
        return no("no building cells")
    plan = float(mask.sum()) * cell * cell
    spacing = mean_spacing(len(xy), plan)

    # 1. The building's direction.
    if theta is None:
        corners = lidar.trace_outline(mask)
        if len(corners) < 4:
            return no("fewer than four boundary points")
        loop = np.asarray(densify([(west + i * cell, south + j * cell) for i, j in corners], 0.25))
        theta = boundary_direction(loop)
        runs = _runs(loop, lidar.OUTLINE_TOLERANCE_M)
        if runs:
            edge = _Edge(loop, xy, reach=2 * cell, bin_m=1.0, out=0.0)
            theta = _squarest(edge, runs, theta, math.radians(SNAP_DEG))
    theta = float(np.mod(theta, math.pi / 2))

    # 2. The cells laid along the building, sized to the scan.
    origin = xy.mean(axis=0)
    q = rotate(xy - origin, -theta)
    size = max(cell, cell_spacings * spacing)
    shortest = max(min_edge, min_edge_spacings * spacing)
    pieces = _pieces(q, size)
    if not pieces:
        return no("no cells")
    cells, w0, s0 = pieces[0]
    if len(pieces) > 1:
        return no("the cells along the building are two buildings")
    traced = lidar.trace_outline(cells)
    if len(traced) < 4:
        return no("fewer than four boundary points")
    ring = ccw([(w0 + i * size, s0 + j * size) for i, j in traced])
    sides: list[_Side] = []
    for k in range(len(ring)):
        (x0, y0), (x1, y1) = ring[k], ring[(k + 1) % len(ring)]
        if y0 == y1:
            sides.append(_Side(0 if x1 > x0 else 2, y0))
        else:
            sides.append(_Side(1 if y1 > y0 else 3, x0))

    # 3. The steps and notches of one cell, on the cells.
    def same(s: list[_Side]) -> list[_Side]:
        return s

    settled = _settle(sides, 1.5 * size, same)
    if settled is None:
        return no("the cells' steps did not settle")

    # 4 and 5. Placed on the points, the short edges out.
    def placed(s: list[_Side]) -> list[_Side]:
        c = _side_corners(s)
        m = len(s)
        new: list[_Side] = []
        for k, side in enumerate(s):
            at = _place(q, side, c[k], c[(k + 1) % m], out=out * spacing, reach=reach, bin_m=bin_m)
            new.append(side if at is None else side._replace(at=at))
        return new

    final = _settle(placed(settled), shortest, placed)
    if final is None or len(final) < 4:
        return no("the placed sides did not settle")
    if float(_signed_lengths(final, _side_corners(final)).min()) <= 0:
        return no("a side turned round")

    # 6. Back to the cells' metres, and checked.
    turned = rotate(_side_corners(final), theta) + origin
    result = [(float(x), float(y)) for x, y in turned]
    if not is_simple_ccw(result):
        return no("the squared ring crosses itself")
    if stair_run(result) >= stairs:
        return no(f"a staircase of {stair_run(result)} short edges (a wall off the two directions)")
    ii, jj = np.meshgrid(np.arange(mask.shape[0]), np.arange(mask.shape[1]), indexing="ij")
    centres = np.column_stack([west + (ii.ravel() + 0.5) * cell, south + (jj.ravel() + 0.5) * cell])
    inside = points_in_ring(centres, np.asarray(result)).reshape(mask.shape)
    misfit = float((inside ^ mask).sum()) * cell * cell / max(ring_perimeter(result), 1e-9)
    if misfit > max_misfit:
        return no(
            f"the squared ring is {misfit:.2f} m from the cells on average, over {max_misfit:g}"
        )
    return result
