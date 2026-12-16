"""``python -m evals.outline_shape``: is the lidar roof outline the right shape, and does it
stay where it is when the points barely change (EVAL_REPORT 139).

:mod:`evals.outline_eval` (EVAL_REPORT 128) scored ways of drawing the outline against a
county's roof outlines and six measured houses, on ``shell.derive``'s defaults of that day.
This harness asks the three questions section 139 needs, on the building the product derives
today (``GEO_SHELL_PIECES=one``, ``GEO_SHELL_OLD_CLASSES=read``, ``GEO_LIDAR_DATUM=nad83``):

* ``shape``: every candidate against the county's roof outlines (overlap, boundary distance,
  the edge's median offset in or out, area, perimeter, long side, corners) and against the
  measured drawings (the walls, the gutter and the roof plan the shell would hand a study);
  ``sweep`` does the same for the fitted outline's settings, one changed at a time.
* ``steady``: every house a coverage run (:mod:`evals.lidar_coverage`) drafts, read again
  five times with 1 % of its points left out (EVAL_REPORT 135.5's test and seeds): how far
  each candidate's perimeter, area, walls and gutter move, and how far the ring itself moves.
  A copy whose building is another set of cells (a neighbour or a tree joined or left) moves
  every candidate; those copies are counted apart, so the outline step is not blamed for them.
* ``drafts``: every cached house of the coverage run: each candidate's roof, wall and gutter
  quantities against today's outline's.
* ``product``: the product's own drafts (:func:`evals.lidar_setups.score`: the shell, the nine
  re-reads of the wall height, the refusals) with ``GEO_LIDAR_OUTLINE`` grid and fitted: every
  drafted row across the coverage houses, and against the measured drawings.
* ``pictures``: one picture a house: the points by height, the footprint on record or the
  county's outline, today's outline and the candidates named.

The candidates (:func:`candidates`) are functions of the building's points and cells
(:class:`evals.outline_eval.Building`) to a ring; the ones the product can draw are checked
equal to ``shell.derive``'s own ring by the tests. Free: cached public points only, no model,
no network. The houses are private homes: every file goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_shape shape --out DIR
    uv run python -m evals.outline_shape sweep --out DIR
    uv run python -m evals.outline_shape steady --out DIR --from RUN --drafted SETUPS.json
    uv run python -m evals.outline_shape drafts --out DIR --from RUN
    uv run python -m evals.outline_shape product --out DIR --from RUN --structures FILE
    uv run python -m evals.outline_shape pictures --out DIR --from RUN --houses h000,h001
    uv run python -m evals.outline_shape report --out DIR

Every stage but ``report`` takes ``--wall-planes``: ``drop``, the product's
``GEO_SHELL_WALL_PLANES`` (the default), or ``keep``, the shell section 139's recorded run was
made with (139.9).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, cast

import numpy as np
from numpy.typing import NDArray

from basis.geo import datum, lidar, shell
from basis.geo import outline as ol
from evals import lidar_coverage as lc
from evals import lidar_setups as ls
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import site_truth as st
from evals.outline_points import buildings_of, house_outline, interior_point

COMPONENT: Final = "outline_shape"
VERSION: Final = "v1"
#: ``shell.derive`` as the gather calls it today, beside the datum move at the house.
SETTINGS: Final[dict[str, Any]] = {"pieces": "one", "old_classes": "read"}
#: ``GEO_SHELL_WALL_PLANES`` for this run (EVAL_REPORT 150), set once by :func:`main` from
#: ``--wall-planes``. ``keep`` is ``shell.derive``'s own default and what section 139's recorded
#: run was made with (the setting came after it); the command line's default is the product's.
_wall_planes: shell.WallPlanes = "keep"
#: EVAL_REPORT 135.5's test: five copies, each leaving out this share, these seeds.
DROP: Final = 0.01
COPY_SEEDS: Final = tuple(range(1000, 1005))
#: A copy whose cells' plan area is this far from the house's own is another building.
OTHER_BUILDING: Final = 0.05
BASELINE: Final = "grid"
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT

Ring = list[tuple[float, float]]
Array = NDArray[np.float64]


# ------------------------------------------------------------------ the candidates


@dataclass(frozen=True)
class Candidate:
    id: str
    name: str
    run: Callable[[oe.Building], Ring]
    #: The value of ``GEO_LIDAR_OUTLINE`` that draws it in the product, where one does.
    product: str | None = None


def _grid(b: oe.Building) -> Ring:
    return [(float(x), float(y)) for x, y in b.shell.roof_outline_m]


def _grid_raw(b: oe.Building) -> Ring:
    return ol.trace_cells(b.mask, west=b.west_m, south=b.south_m, cell=lidar.CELL_M, tolerance=0.0)


def _alpha_raw(b: oe.Building, k: float = lidar.ALPHA_SPACINGS) -> Ring:
    return ol.alpha_shape(b.roof_xy, k * b.spacing)


def _alpha(b: oe.Building) -> Ring:
    return lidar.alpha_ring(b.roof_xy[:, 0], b.roof_xy[:, 1], b.plan_m2) or _grid(b)


def _or(ring: Ring, other: Ring) -> Ring:
    return ring if len(ring) >= 3 else other


def _grown(ring: Ring, d: float) -> Ring:
    """The ring moved ``d`` outward; itself where it cannot be moved."""
    return _or(ol.grow(ring, d), ring) if d and len(ring) >= 3 else ring


def _squared(make: Callable[[oe.Building], Ring]) -> Callable[[oe.Building], Ring]:
    """EVAL_REPORT 128's squaring: every edge of the ring on one of two directions."""

    def run(b: oe.Building) -> Ring:
        ring = make(b)
        return ol.regularize(ring, oe.building_direction(b)) if ring else ring

    return run


def _dense(ring: Ring, step: float = 0.25) -> Ring:
    """A ring with a point at least every ``step`` metres (a cell trace has only corners)."""
    if len(ring) < 3:
        return ring
    return [(float(x), float(y)) for x, y in oe.sample_boundary(np.asarray(ring), step)]


def plane_direction(b: oe.Building) -> float | None:
    """The building's direction from its roof planes: the way each sloped plane faces, mod a
    quarter turn, weighted by the plane's points (the lines' search of
    :func:`basis.geo.outline.direction_of`). ``None`` for a roof with no sloped plane."""
    angles, weights = [], []
    for q, (normal, _) in enumerate(b.planes):
        slope = math.degrees(math.acos(min(1.0, abs(float(normal[2])))))
        if slope < 5.0:
            continue
        angles.append(math.atan2(float(normal[1]), float(normal[0])))
        weights.append(float((b.plane_of == q).sum()))
    if not angles:
        return None
    return ol.direction_of(np.asarray(angles), np.asarray(weights))


def _fit(
    b: oe.Building,
    *,
    spacings: float = lidar.ALPHA_SPACINGS,
    edge: float = 0.0,
    direction: str = "lines",
    **keywords: Any,
) -> Ring:
    """Lines fitted to the alpha shape's boundary points and squared
    (:func:`basis.geo.outline.fit_square`), moved ``edge`` point spacings outward; the alpha
    outline (moved the same) where no such ring can be drawn."""
    theta = plane_direction(b) if direction == "planes" else None
    ring = ol.fit_square(_alpha_raw(b, spacings), theta, **keywords)
    return _grown(_or(ring, _alpha(b)), edge * b.spacing)


def _fitted(b: oe.Building, *, out: float = 0.0, **fit: Any) -> Ring:
    """The fitted outline (:func:`basis.geo.outline.fitted_outline`): the cells say which
    edges the roof has, the roof points say where each is; ``out`` point spacings outward.
    Today's outline where no such ring can be drawn."""
    ring = ol.fitted_outline(
        b.mask,
        b.roof_xy,
        west=b.west_m,
        south=b.south_m,
        cell=lidar.CELL_M,
        out=out * b.spacing,
        **fit,
    )
    return _or(ring, _grid(b))


def cells_loop(b: oe.Building) -> Ring:
    """The cells' boundary with a point every 0.25 m: what the fitted outline's runs are cut
    from."""
    corners = lidar.trace_outline(b.mask)
    return ol.densify(
        [(b.west_m + i * lidar.CELL_M, b.south_m + j * lidar.CELL_M) for i, j in corners], 0.25
    )


def _fitted_cells(b: oe.Building) -> Ring:
    """The fitted outline's lines left on the cells' boundary (no roof point moves one)."""
    return _or(ol.fit_square(cells_loop(b), free_min=ol.FREE_MIN_M), _grid(b))


def _square(b: oe.Building, **keywords: Any) -> Ring:
    """The squared outline (:func:`basis.geo.outline.squared_outline`, EVAL_REPORT 172): the
    building's rectangles on cells laid along its direction, each edge on the roof's edge.
    Today's outline where it draws none, as the product does."""
    ring = ol.squared_outline(
        b.mask, b.roof_xy, west=b.west_m, south=b.south_m, cell=lidar.CELL_M, **keywords
    )
    return _or(ring, _grid(b))


def squared_sweep() -> tuple[Candidate, ...]:
    """The squared outline's settings tried one at a time (EVAL_REPORT 172)."""
    out = [Candidate("squared", "squared, as built", _square, "squared")]

    def add(cid: str, name: str, **keywords: Any) -> None:
        out.append(Candidate(cid, name, lambda b: _square(b, **keywords)))

    for move in (0.0, 0.25, 0.75, 1.0):
        add(f"sq out {move:g}", f"moved out {move:g} point spacings (built: 0.5)", out=move)
    for short in (0.75, 1.5, 2.0):
        add(f"sq min {short:g}", f"edges under {short:g} m taken out (built: 1)", min_edge=short)
    add("sq bin 0.5", "the outermost point of every 0.5 m (built: 1)", bin_m=0.5)
    add("sq reach 0.5", "roof points within 0.5 m inside a line (built: 1)", reach=0.5)
    add("sq no check", "no check against the cells (built: 1 m)", max_misfit=math.inf)
    add(
        "sq fixed",
        "cells and shortest edge not sized to the scan (built: 1.25 and 2.5 spacings)",
        cell_spacings=0.0,
        min_edge_spacings=0.0,
    )
    add("sq no stairs", "no staircase refusal (built: 8 short edges)", stairs=10**6)
    for k in (2.0, 3.0):
        add(f"sq edge {k:g}", f"shortest edge {k:g} spacings (built: 2.5)", min_edge_spacings=k)
    return tuple(out)


def candidates() -> tuple[Candidate, ...]:
    """Every outline compared, today's first."""
    return (
        Candidate("grid", "Today: 0.5 m cells traced, simplified at 0.71 m", _grid, "grid"),
        Candidate("grid-raw", "The cells' boundary, every stair step", _grid_raw),
        Candidate("grid+square", "Today's, every edge squared (section 128)", _squared(_grid)),
        Candidate("alpha", "Alpha shape at 1.5 spacings, simplified at 0.71 m", _alpha, "alpha"),
        Candidate(
            "alpha-raw",
            "Alpha shape, every boundary point",
            lambda b: _or(_alpha_raw(b), _grid(b)),
        ),
        Candidate(
            "alpha+edge",
            "Alpha shape moved out half a point spacing",
            lambda b: _grown(_alpha(b), 0.5 * b.spacing),
        ),
        Candidate("alpha+square", "Alpha shape, every edge squared", _squared(_alpha)),
        Candidate(
            "alpha+square+edge",
            "Alpha shape squared, moved out half a spacing",
            lambda b: _grown(_squared(_alpha)(b), 0.5 * b.spacing),
        ),
        Candidate(
            "alpha+lines",
            "Free lines fitted to the alpha boundary (section 128)",
            lambda b: _or(ol.fit_lines(_alpha_raw(b)), _alpha(b)),
        ),
        Candidate("alpha+fit", "Squared lines fitted to the alpha boundary", _fit),
        Candidate(
            "alpha+fit+edge",
            "The same, moved out half a point spacing",
            lambda b: _fit(b, edge=0.5),
        ),
        Candidate(
            "fitted-cells",
            "Squared lines fitted to the cells' boundary, left on the cells",
            _fitted_cells,
        ),
        Candidate(
            "fitted",
            "The same lines, each on the outermost roof point of every metre beside it",
            _fitted,
            "fitted",
        ),
        Candidate(
            "fitted+edge",
            "The same, moved out half a point spacing",
            lambda b: _fitted(b, out=0.5),
        ),
        Candidate(
            "squared",
            "Squared (172): rectangles on cells laid along the building, edges on the roof's edge",
            _square,
            "squared",
        ),
        Candidate(
            "box",
            "The smallest rectangle round the roof points (floor)",
            lambda b: _or(ol.min_area_rectangle(b.roof_xy), _grid(b)),
        ),
    )


def sweep() -> tuple[Candidate, ...]:
    """The fitted outline's settings tried one at a time, beside the outline as built."""
    out = [Candidate("fitted", "fitted, as built", _fitted)]

    def add(cid: str, name: str, **keywords: Any) -> None:
        out.append(Candidate(cid, name, lambda b: _fitted(b, **keywords)))

    for move in (0.25, 0.5, 0.75, 1.0):
        add(f"out {move:g}", f"moved out {move:g} point spacings", out=move)
    for deg in (10.0, 15.0, 25.0, 30.0):
        add(f"snap {deg:g}", f"squared within {deg:g} degrees (built: 20)", snap_deg=deg)
    for tol in (0.5, 1.0):
        add(f"tol {tol:g}", f"runs split at {tol:g} m (built: 0.71)", tolerance=tol)
    for short in (0.5, 1.5, 2.0):
        add(f"min {short:g}", f"edges under {short:g} m taken out (built: 1)", min_edge=short)
    for width in (0.5, 2.0):
        add(f"bin {width:g}", f"the outermost point of every {width:g} m (built: 1)", bin_m=width)
    add("quantile", "each line from its points' 10th and 40th percentiles", how="quantile")
    add(
        "quantile 1.5",
        "the same, on the points within 1.5 m of the cells' edge",
        how="quantile",
        reach=1.5,
    )
    for reach in (0.75, 1.5):
        add(f"reach {reach:g}", f"roof points within {reach:g} m of the cells' edge", reach=reach)
    add("no turn", "the direction not refined on the roof points", refine=False)
    add("opened", "the cells first cleared of what is under three cells wide", open_cells=True)
    for long in (0.0, 2.0, 3.0, 8.0):
        add(
            f"free {long:g}",
            f"runs of {long:g} m or more keep their own direction (built: 5)",
            free_min=long,
        )
    add(
        "free 0 opened",
        "every run its own direction, the cells opened",
        free_min=0.0,
        open_cells=True,
    )
    return tuple(out)


def draw(b: oe.Building, cands: Sequence[Candidate]) -> dict[str, tuple[Ring, float]]:
    """Each candidate's ring and the CPU seconds the outline step took. A candidate whose
    ring is not a simple counter-clockwise ring gives today's (it could not be drafted from)."""
    out: dict[str, tuple[Ring, float]] = {}
    for c in cands:
        started = time.process_time()
        ring = [(float(x), float(y)) for x, y in c.run(b)]
        seconds = time.process_time() - started
        if not ol.is_simple_ccw(ring):
            ring = _grid(b)
        out[c.id] = (ring, seconds)
    return out


# ------------------------------------------------------------------ what a ring is scored on


def edge_offset(candidate: Ring, truth: Ring) -> float:
    """The median distance of the candidate's boundary outside the truth's (negative: inside),
    in metres: each boundary sampled every 5 cm, the candidate's samples signed by whether they
    lie outside the truth and the truth's by whether they lie inside the candidate. A porch one
    of them leaves out moves a mean; it does not move the median of a whole boundary."""
    c, t = np.asarray(ol.ccw(candidate)), np.asarray(ol.ccw(truth))
    cs, ts = oe.sample_boundary(c), oe.sample_boundary(t)
    out = oe.distance_to(cs, t)[0] * np.where(oe.points_in(cs, t), -1.0, 1.0)
    back = oe.distance_to(ts, c)[0] * np.where(oe.points_in(ts, c), 1.0, -1.0)
    return float(np.median(np.concatenate([out, back])))


def right_angles(ring: Ring, within_deg: float = 2.0) -> float:
    """The share of the ring's corners that turn a right angle (to ``within_deg``)."""
    p = np.asarray(ring, dtype=np.float64)
    if len(p) < 3:
        return 0.0
    d = np.roll(p, -1, axis=0) - p
    prev = np.roll(d, 1, axis=0)
    turn = np.degrees(
        np.abs(np.arctan2(prev[:, 0] * d[:, 1] - prev[:, 1] * d[:, 0], (prev * d).sum(axis=1)))
    )
    return float((np.abs(turn - 90.0) <= within_deg).mean())


def shortest_edge(ring: Ring) -> float:
    p = np.asarray(ring, dtype=np.float64)
    return float(np.hypot(*(np.roll(p, -1, axis=0) - p).T).min()) if len(p) >= 2 else 0.0


def look(ring: Ring) -> dict[str, float]:
    """What a reader sees in a ring with no truth beside it."""
    return {
        "corners": float(len(ring)),
        "right_angle_share": right_angles(ring),
        "shortest_edge_m": shortest_edge(ring),
        "edges_under_1m": float(
            (np.hypot(*(np.roll(np.asarray(ring), -1, axis=0) - np.asarray(ring)).T) < 1.0).sum()
        ),
    }


def shape(candidate: Ring, truth: Ring) -> dict[str, float]:
    """:func:`evals.outline_eval.shape_metrics`, the edge's offset, the long side and the look."""
    got = oe.shape_metrics(candidate, truth)
    long_c, long_t = shell.long_side(candidate), shell.long_side(truth)
    return {
        **got,
        "edge_offset_m": edge_offset(candidate, truth),
        "long_side_pct": (long_c - long_t) / long_t * 100.0,
        **look(candidate),
    }


def between(a: Ring, b: Ring) -> float:
    """How far one ring is from another: the mean distance between their boundaries, both ways."""
    pa, pb = np.asarray(ol.ccw(a)), np.asarray(ol.ccw(b))
    sa, sb = oe.sample_boundary(pa, 0.1), oe.sample_boundary(pb, 0.1)
    return float(np.concatenate([oe.distance_to(sa, pb)[0], oe.distance_to(sb, pa)[0]]).mean())


def quantities(b: oe.Building, ring: Ring) -> dict[str, float | None]:
    """What the shell hands a study from this ring (:func:`evals.outline_eval.downstream`)
    and, for the roof row, the ring's plan area times the planes' slope factor."""
    d = oe.downstream(b, ring)
    s = b.shell
    factor = (
        s.roof_area_m2 / s.roof_plan_m2 if s.roof_area_m2 is not None and s.roof_plan_m2 else None
    )
    plan = d["roof_plan_drawn_m2"]
    return {
        **d,
        "roof_m2": plan * factor if plan is not None and factor is not None else None,
    }


# ------------------------------------------------------------------ the houses


def subset(points: shell.ShellPoints, seed: int, drop: float = DROP) -> shell.ShellPoints:
    """The points with ``drop`` of them left out at random (section 135.5's copy)."""
    keep = np.random.default_rng(seed).random(points.x.size) >= drop
    return shell.ShellPoints(
        points.x[keep],
        points.y[keep],
        points.z[keep],
        points.cls[keep],
        points.return_number[keep],
        points.number_of_returns[keep],
        points.project,
    )


def build(
    points: shell.ShellPoints, lon: float, lat: float, box: Sequence[float]
) -> oe.Building | None:
    """The building as the gather derives it today, on the pin's datum."""
    return oe.rebuild(
        points,
        lon,
        lat,
        box,
        shift_m=datum.lidar_shift_m(lat, lon),
        wall_planes=_wall_planes,
        **SETTINGS,
    )


@dataclass(frozen=True)
class House:
    id: str
    points: shell.ShellPoints
    lon: float
    lat: float
    box: tuple[float, float, float, float]
    #: The county's outline of the house or the footprint on record, east and north of the pin.
    reference: Ring
    truths: Mapping[str, float]
    meta: Mapping[str, Any]


def _box(meta: Mapping[str, Any]) -> tuple[float, float, float, float]:
    return lc.mercator_box(meta["box_lonlat"])


def fairfax_houses(folder: Path, truth_dir: Path) -> Iterator[House]:
    """The county's houses with cached points and the county's outline of each (the parcel's
    house and every outline joined to it, as one ring: :mod:`evals.outline_eval`)."""
    for parcel in st.load_all(truth_dir):
        sub = folder / parcel.id
        if not (sub / "points.npz").is_file():
            continue
        found = house_outline(parcel, sub)
        if found is None:
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        lon, lat = interior_point(found[1])
        rings = [oe.local_ring(r, lon, lat) for r in buildings_of(parcel, sub)]
        parts = oe.house_parts(rings, found[0])
        truth = rings[found[0]] if len(parts) == 1 else oe.union_ring([rings[k] for k in parts])
        yield House(
            parcel.id,
            measure_points.load_points(sub),
            lon,
            lat,
            _box(meta),
            truth,
            {},
            {"project": meta.get("project"), "truth_parts": len(parts)},
        )


def habs_houses(folder: Path, truth_dir: Path) -> Iterator[House]:
    """The measured houses still standing unchanged, with cached points."""
    for house in mt.load_all(truth_dir):
        sub = folder / house.id
        if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        yield House(
            house.id,
            measure_points.load_points(sub),
            house.location.lon,
            house.location.lat,
            _box(meta),
            [],
            {k: v.value for k, v in mt.truths(house).items()},
            {"project": meta.get("project")},
        )


def coverage_houses(run: Path, names: Sequence[str] | None = None) -> Iterator[House]:
    """A coverage run's houses with cached points, each with the footprint on record."""
    for sub in sorted((run / "houses").iterdir()):
        if not (sub / "points.npz").is_file() or (names is not None and sub.name not in names):
            continue
        house, meta = (
            json.loads((sub / f).read_text(encoding="utf-8")) for f in ("house.json", "points.json")
        )
        lon, lat = house["pin"]
        ring = house.get("ring") or []
        yield House(
            sub.name,
            measure_points.load_points(sub),
            float(lon),
            float(lat),
            _box(meta),
            oe.local_ring(ring, lon, lat) if len(ring) >= 3 else [],
            {},
            {"project": meta.get("project"), "state": house.get("state")},
        )


# ------------------------------------------------------------------ shape


HABS_PAIRS: Final = {
    "roof_plan_drawn_m2": ("roof_plan_sf", SQM_TO_SF),
    "perimeter_m": ("perimeter_ft", M_TO_FT),
    "long_side_m": ("long_side_ft", M_TO_FT),
    "wall_face_m2": ("wall_area_gross_sf", SQM_TO_SF),
    "gutter_m": ("gutter_ft", M_TO_FT),
    "eave_main_m": ("eave_height_ft", M_TO_FT),
}


def score_fairfax(
    houses: Sequence[House], cands: Sequence[Candidate]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """Each county house under every candidate. A house is scored when today's outline and the
    county's correspond (each covers half the other: the ISPRS benchmark's rule)."""
    out: dict[str, dict[str, Any]] = {}
    left: list[dict[str, str]] = []
    for h in houses:
        b = build(h.points, h.lon, h.lat, h.box)
        if b is None:
            left.append({"id": h.id, "why": "the shell drafted no outline"})
            continue
        today = _grid(b)
        inter = oe.intersection_area(today, h.reference)
        if inter < 0.5 * ol.signed_area(h.reference) or inter < 0.5 * ol.signed_area(today):
            left.append({"id": h.id, "why": "today's outline and the county's do not correspond"})
            continue
        rings = draw(b, cands)
        out[h.id] = {
            "spacing_m": b.spacing,
            "density": b.density,
            "classification": b.classification,
            "truth": h.reference,
            "truth_direction_deg": math.degrees(ol.dominant_direction(h.reference)),
            "directions_deg": directions(b),
            "rings": {cid: ring for cid, (ring, _) in rings.items()},
            "cpu_s": {cid: sec for cid, (_, sec) in rings.items()},
            "scores": {cid: shape(ring, h.reference) for cid, (ring, _) in rings.items()},
        }
    return out, left


RUNS: Final = "the simplified runs of the cells' boundary"
CHORDS: Final = "3 m chords of the cells' boundary"
BUILT: Final = "3 m chords, refined on the roof points (built)"


def directions(b: oe.Building) -> dict[str, float | None]:
    """The building's direction by each estimate, in degrees."""
    loop = np.asarray(cells_loop(b), dtype=np.float64).reshape(-1, 2)
    runs = ol._runs(loop, lidar.OUTLINE_TOLERANCE_M) if len(loop) >= 4 else []
    out: dict[str, float | None] = {
        "today's outline's edges": oe.direction_today(b),
        "the smallest rectangle": oe.direction_mbr(b),
        "free lines on the alpha boundary at 2 spacings (section 128)": oe.building_direction(b),
        "the roof planes": plane_direction(b),
        RUNS: None,
        f"{RUNS}, refined on the roof points": None,
        CHORDS: None,
        BUILT: None,
    }
    if runs:
        edge = ol._Edge(loop, b.roof_xy, reach=2 * lidar.CELL_M, bin_m=1.0, out=0.0)
        snap = math.radians(ol.SNAP_DEG)
        chords = [loop[r[-1]] - loop[r[0]] for r in runs]
        fits = [
            ol._tls(loop[r])[1] if len(r) >= 3 else c for r, c in zip(runs, chords, strict=True)
        ]
        of_runs = ol.direction_of(
            np.array([math.atan2(float(f[1]), float(f[0])) for f in fits]),
            np.array([float(np.hypot(c[0], c[1])) for c in chords]),
        )
        of_chords = ol.boundary_direction(loop)
        out[RUNS] = of_runs
        out[f"{RUNS}, refined on the roof points"] = ol._squarest(edge, runs, of_runs, snap)
        out[CHORDS] = of_chords
        out[BUILT] = ol._squarest(edge, runs, of_chords, snap)
    return {k: None if v is None else math.degrees(v) for k, v in out.items()}


def turned(a: float, b: float) -> float:
    """The angle between two directions that mean the same every quarter turn, in degrees."""
    return abs(math.remainder(a - b, 90.0))


def turn_table(houses: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """How far each direction estimate turns between a house and its copies of the same cells:
    the worst turn a house, over the houses."""
    names = list(next(iter(houses.values()))["directions_deg"]) if houses else []
    rows = []
    for name in names:
        worst = []
        for h in houses.values():
            own = h["directions_deg"].get(name)
            if own is None:
                continue
            turns = [
                turned(c[name], own)
                for c, plan in zip(h["copies_directions_deg"], h["copies_plan_m2"], strict=True)
                if c is not None
                and c.get(name) is not None
                and plan is not None
                and abs(plan - h["plan_m2"]) <= OTHER_BUILDING * h["plan_m2"]
            ]
            if turns:
                worst.append(max(turns))
        if worst:
            rows.append(
                {
                    "estimate": name,
                    "n": len(worst),
                    "median_deg": statistics.median(worst),
                    "p90_deg": float(np.percentile(worst, 90)),
                    "over_2": sum(v > 2 for v in worst),
                    "over_5": sum(v > 5 for v in worst),
                    "over_10": sum(v > 10 for v in worst),
                }
            )
    return rows


def score_habs(houses: Sequence[House], cands: Sequence[Candidate]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for h in houses:
        b = build(h.points, h.lon, h.lat, h.box)
        if b is None:
            continue
        rings = draw(b, cands)
        out[h.id] = {
            "spacing_m": b.spacing,
            "density": b.density,
            "truths": dict(h.truths),
            "rings": {cid: ring for cid, (ring, _) in rings.items()},
            "cpu_s": {cid: sec for cid, (_, sec) in rings.items()},
            "quantities": {cid: quantities(b, ring) for cid, (ring, _) in rings.items()},
            "look": {cid: look(ring) for cid, (ring, _) in rings.items()},
        }
    return out


def _mean(values: Sequence[float]) -> float:
    return statistics.fmean(values) if values else math.nan


def fairfax_table(
    scored: Mapping[str, Mapping[str, Any]], cands: Sequence[Candidate], baseline: str = BASELINE
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    ids = sorted(scored)
    if not ids:
        return rows
    for c in cands:
        s = [scored[h]["scores"][c.id] for h in ids]
        base = [scored[h]["scores"][baseline] for h in ids]
        iou = [x["iou"] for x in s]
        row: dict[str, Any] = {
            "candidate": c.id,
            "name": c.name,
            "n": len(s),
            "iou_mean": _mean(iou),
            "iou_median": statistics.median(iou),
            "iou_worst": min(iou),
            "iou_worst_id": ids[int(np.argmin(iou))],
            "dist_mean_m": _mean([x["dist_mean_m"] for x in s]),
            "hausdorff_mean_m": _mean([x["hausdorff_m"] for x in s]),
            "edge_offset_median_m": statistics.median(x["edge_offset_m"] for x in s),
            "area_signed_pct": _mean([x["area_pct"] for x in s]),
            "area_abs_pct": _mean([abs(x["area_pct"]) for x in s]),
            "perimeter_signed_pct": _mean([x["perimeter_pct"] for x in s]),
            "perimeter_abs_pct": _mean([abs(x["perimeter_pct"]) for x in s]),
            "long_side_signed_pct": _mean([x["long_side_pct"] for x in s]),
            "long_side_abs_pct": _mean([abs(x["long_side_pct"]) for x in s]),
            "corner_ratio": _mean([x["corner_ratio"] for x in s]),
            "corners": _mean([x["corners"] for x in s]),
            "truth_corners": _mean([x["truth_corners"] for x in s]),
            "right_angle_share": _mean([x["right_angle_share"] for x in s]),
            "edges_under_1m": _mean([x["edges_under_1m"] for x in s]),
            "cpu_s_median": statistics.median(scored[h]["cpu_s"][c.id] for h in ids),
        }
        if c.id != baseline:
            row["vs_today"] = {
                "iou": oe.paired([x["iou"] for x in base], iou),
                "dist_mean_m": oe.paired(
                    [x["dist_mean_m"] for x in base], [x["dist_mean_m"] for x in s]
                ),
                "area_abs_pct": oe.paired(
                    [abs(x["area_pct"]) for x in base], [abs(x["area_pct"]) for x in s]
                ),
                "perimeter_abs_pct": oe.paired(
                    [abs(x["perimeter_pct"]) for x in base], [abs(x["perimeter_pct"]) for x in s]
                ),
            }
            row["worse"] = [
                h for h, x, y in zip(ids, s, base, strict=True) if x["iou"] < y["iou"] - 0.01
            ]
            row["better"] = sum(x["iou"] > y["iou"] + 0.01 for x, y in zip(s, base, strict=True))
        rows.append(row)
    return rows


def habs_table(
    scored: Mapping[str, Mapping[str, Any]], cands: Sequence[Candidate], baseline: str = BASELINE
) -> list[dict[str, Any]]:
    rows = []
    for c in cands:
        for qty, (truth_key, factor) in HABS_PAIRS.items():
            errs: list[tuple[str, float, float]] = []
            for hid in sorted(scored):
                h = scored[hid]
                t = h["truths"].get(truth_key)
                got = h["quantities"][c.id].get(qty)
                base = h["quantities"][baseline].get(qty)
                if t is None or got is None or base is None:
                    continue
                errs.append((hid, (got * factor - t) / t * 100.0, (base * factor - t) / t * 100.0))
            if not errs:
                continue
            row: dict[str, Any] = {
                "candidate": c.id,
                "quantity": truth_key,
                "n": len(errs),
                "signed_pct": _mean([e[1] for e in errs]),
                "abs_pct": _mean([abs(e[1]) for e in errs]),
                "worst_abs_pct": max(abs(e[1]) for e in errs),
                "per_house_pct": {e[0]: e[1] for e in errs},
            }
            if c.id != baseline:
                row["abs_vs_today"] = oe.paired(
                    [abs(e[2]) for e in errs], [abs(e[1]) for e in errs]
                )
                row["worse"] = [e[0] for e in errs if abs(e[1]) > abs(e[2]) + 1.0]
            rows.append(row)
    return rows


def direction_table(scored: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each direction estimate against the county outline's own direction, mod a quarter turn."""
    names: list[str] = []
    for h in scored.values():
        names = list(h["directions_deg"])
        break
    rows = []
    for name in names:
        err = []
        missing = 0
        for h in scored.values():
            got = h["directions_deg"][name]
            if got is None or math.isnan(got):
                missing += 1
                continue
            err.append(abs((got - h["truth_direction_deg"] + 45.0) % 90.0 - 45.0))
        if err:
            rows.append(
                {
                    "estimate": name,
                    "n": len(err),
                    "none": missing,
                    "mean_deg": _mean(err),
                    "median_deg": statistics.median(err),
                    "worst_deg": max(err),
                    "within_2_deg": sum(e <= 2.0 for e in err),
                }
            )
    return rows


# ------------------------------------------------------------------ the product's own drafts


#: ``GEO_LIDAR_OUTLINE`` as the product is set today, and with the outline this section built.
PRODUCT_OUTLINES: Final[tuple[lidar.OutlineMethod, ...]] = ("grid", "fitted")
#: The two outlines the ``product`` stage compares and ``GEO_SHELL_KEEP`` for it, set once by
#: :func:`main` from ``--outlines`` and ``--keep``. The defaults are section 139's run (the
#: keep came after it, section 154); EVAL_REPORT 172 runs ``grid,squared`` with ``larger``.
_outlines: tuple[lidar.OutlineMethod, ...] = PRODUCT_OUTLINES
_keep: shell.KeepWhen = "off"
#: The measured quantity each drafted row is scored against.
PRODUCT_TRUTHS: Final = {
    "siding": "wall_area_gross_sf",
    "roof": "roof_area_sf",
    "gutter": "gutter_ft",
}


def product_setups() -> list[ls.Setup]:
    """Today's product (:data:`evals.lidar_setups.SETUPS`'s ``wall height``: one piece, old
    classes read, the cut-roof and size refusals, nine re-reads of the wall height) under each
    outline: the shell, the re-reads and the drafts are the product's own code. Under
    ``--wall-planes drop`` the base is ``wall planes`` (the same, and
    ``GEO_SHELL_WALL_PLANES`` drop: EVAL_REPORT 150)."""
    base = ls.SETUPS["wall height" if _wall_planes == "keep" else "wall planes"]
    kept = "" if _keep == "off" else f"; GEO_SHELL_KEEP {_keep}"
    return [
        replace(
            base,
            name=f"GEO_LIDAR_OUTLINE={how}",
            what=f"{base.what}{kept}; GEO_LIDAR_OUTLINE {how}",
            derive={**base.derive, "outline": how},
            keep=_keep,
        )
        for how in _outlines
    ]


def _amount(quantity: str) -> float:
    return float(quantity.split()[0])


def product_rows(
    folder: Path, pin: tuple[float, float], structure: Mapping[str, Any] | None
) -> dict[str, dict[str, Any]]:
    """One house's stored points through the product under each outline."""
    meta = json.loads((folder / "points.json").read_text(encoding="utf-8"))
    return ls.score(
        measure_points.load_points(folder),
        pin,
        meta["box_lonlat"],
        product_setups(),
        project=meta.get("project"),
        structure=structure,
    )


def product_table(houses: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Each drafted row under the new outline against today's: the houses that have it under
    both, how far the quantity moves, and the houses that lose or gain the row."""
    today, new = (s.name for s in product_setups())
    rows = []
    for label in lc.LABELS:
        both, lost, gained = {}, [], []
        for name, by in houses.items():
            a, b = by[today]["quantities"].get(label), by[new]["quantities"].get(label)
            if a is not None and b is not None and _amount(a) > 0:
                both[name] = 100 * (_amount(b) - _amount(a)) / _amount(a)
            elif a is not None and b is None:
                lost.append(name)
            elif b is not None and a is None:
                gained.append(name)
        changes = list(both.values())
        rows.append(
            {
                "label": label,
                "today": sum(label in by[today]["labels"] for by in houses.values()),
                "new": sum(label in by[new]["labels"] for by in houses.values()),
                "lost": sorted(lost),
                "lost_why": {n: houses[n][new]["skipped"].get(label) for n in sorted(lost)},
                "gained": sorted(gained),
                "both": len(both),
                "median_pct": statistics.median(changes) if changes else None,
                "median_abs_pct": statistics.median(abs(c) for c in changes) if changes else None,
                "mean_pct": _mean(changes) if changes else None,
                "over_5": sum(abs(c) > 5 for c in changes),
                "over_10": sum(abs(c) > 10 for c in changes),
                "over_20": sorted(n for n, c in both.items() if abs(c) > 20),
                "unchanged": sum(c == 0 for c in changes),
            }
        )
    return rows


def product_habs_table(houses: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each drafted row against the measured drawings, under each outline."""
    names = [s.name for s in product_setups()]
    rows = []
    for label, truth in PRODUCT_TRUTHS.items():
        errs: dict[str, dict[str, float]] = {n: {} for n in names}
        for house, h in houses.items():
            want = h["truths"].get(truth)
            if want is None:
                continue
            for n in names:
                got = h["rows"][n]["quantities"].get(label)
                if got is not None:
                    errs[n][house] = 100 * (_amount(got) - want) / want
        shared = sorted(set.intersection(*(set(e) for e in errs.values())))
        for n in names:
            e = [errs[n][x] for x in shared]
            row: dict[str, Any] = {
                "label": label,
                "truth": truth,
                "setup": n,
                "n": len(e),
                "drafted": len(errs[n]),
                "mean_pct": _mean(e) if e else None,
                "mean_abs_pct": _mean([abs(v) for v in e]) if e else None,
                "worst_abs_pct": max((abs(v) for v in e), default=None),
                "houses": {x: errs[n][x] for x in sorted(errs[n])},
            }
            if n != names[0] and e:
                row["abs_vs_today"] = oe.paired(
                    [abs(errs[names[0]][x]) for x in shared], [abs(v) for v in e]
                )
            rows.append(row)
    return rows


def render_product(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Row | Drafted today | With the new outline | Lost | Gained | Both | Change: median "
        "% | Median abs % | Mean % | Over 5 % | Over 10 % | Over 20 % (houses) | Unchanged |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['label']} | {r['today']} | {r['new']} | {', '.join(r['lost']) or 'none'} | "
            f"{', '.join(r['gained']) or 'none'} | {r['both']} | {_f(r['median_pct'])} | "
            f"{_f(r['median_abs_pct'])} | {_f(r['mean_pct'])} | {r['over_5']} | {r['over_10']} | "
            f"{', '.join(r['over_20']) or 'none'} | {r['unchanged']} |"
        )
    return "\n".join(out)


def render_product_habs(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Row (measured as) | Outline | Houses with both | Mean error % | Mean abs % | Worst "
        "abs % | Abs error against today's (95 %) | Each house, % |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        each = ", ".join(f"{k} {v:+.1f}" for k, v in r["houses"].items())
        out.append(
            f"| {r['label']} ({r['truth']}) | {r['setup']} | {r['n']} | {_f(r['mean_pct'])} | "
            f"{_f(r['mean_abs_pct'])} | {_f(r['worst_abs_pct'])} | "
            f"{_pm(r['abs_vs_today'], 1) if 'abs_vs_today' in r else ''} | {each} |"
        )
    return "\n".join(out)


# ------------------------------------------------------------------ steady


STEADY_KEYS: Final = ("roof_perimeter_m", "roof_plan_drawn_m2", "perimeter_m", "gutter_m")


def steadiness(h: House, cands: Sequence[Candidate]) -> dict[str, Any] | None:
    """One house and its five copies under every candidate: each quantity on each, how far
    each copy's ring is from the house's own, and each copy's cells' plan area."""
    b = build(h.points, h.lon, h.lat, h.box)
    if b is None:
        return None
    own = draw(b, cands)
    row: dict[str, Any] = {
        "plan_m2": b.plan_m2,
        "roof_points": len(b.roof_xy),
        "spacing_m": b.spacing,
        "copies_plan_m2": [],
        "own": {cid: _steady_values(b, ring) for cid, (ring, _) in own.items()},
        "look": {cid: look(ring) for cid, (ring, _) in own.items()},
        "cpu_s": {cid: sec for cid, (_, sec) in own.items()},
        "copies": {c.id: [] for c in cands},
        "ring_moved_m": {c.id: [] for c in cands},
        "directions_deg": directions(b),
        "copies_directions_deg": [],
    }
    for seed in COPY_SEEDS:
        b2 = build(subset(h.points, seed), h.lon, h.lat, h.box)
        row["copies_plan_m2"].append(None if b2 is None else b2.plan_m2)
        row["copies_directions_deg"].append(None if b2 is None else directions(b2))
        if b2 is None:
            for c in cands:
                row["copies"][c.id].append(None)
                row["ring_moved_m"][c.id].append(None)
            continue
        for cid, (ring, _) in draw(b2, cands).items():
            row["copies"][cid].append(_steady_values(b2, ring))
            row["ring_moved_m"][cid].append(between(own[cid][0], ring))
    return row


def _steady_values(b: oe.Building, ring: Ring) -> dict[str, float | None]:
    q = quantities(b, ring)
    return {k: q[k] for k in STEADY_KEYS}


def read_median(
    points: shell.ShellPoints, h: House, cands: Sequence[Candidate], reads: int = shell.REREADS
) -> dict[str, Any] | None:
    """Each quantity as the median of ``reads`` re-reads of ``points``, each leaving out 1 %
    of them with the seeds :func:`basis.geo.shell.reread_wall_height` uses (so the product
    has these shells already: it derives one per re-read for the wall height). A quantity
    fewer than half the re-reads draft is None; None when fewer than half find a building."""
    plans: list[float] = []
    values: dict[str, dict[str, list[float]]] = {c.id: {k: [] for k in STEADY_KEYS} for c in cands}
    for k in range(reads):
        b = build(subset(points, shell.REREAD_SEED + k, shell.REREAD_DROP), h.lon, h.lat, h.box)
        if b is None:
            continue
        plans.append(b.plan_m2)
        for cid, (ring, _) in draw(b, cands).items():
            for key, v in _steady_values(b, ring).items():
                if v is not None:
                    values[cid][key].append(v)
    if 2 * len(plans) < reads:
        return None
    return {
        "plan_m2": statistics.median(plans),
        "values": {
            cid: {
                key: statistics.median(vs) if 2 * len(vs) >= reads else None
                for key, vs in by.items()
            }
            for cid, by in values.items()
        },
    }


def reads_steadiness(h: House, cands: Sequence[Candidate]) -> dict[str, Any] | None:
    """:func:`steadiness` with every quantity the median of nine re-reads: the house's own
    points and its five copies, each re-read nine times. A row :func:`steady_table` reads."""
    began = time.process_time()
    own = read_median(h.points, h, cands)
    if own is None:
        return None
    row: dict[str, Any] = {
        "plan_m2": own["plan_m2"],
        "copies_plan_m2": [],
        "own": own["values"],
        "copies": {c.id: [] for c in cands},
        "ring_moved_m": {c.id: [None] * len(COPY_SEEDS) for c in cands},
    }
    for seed in COPY_SEEDS:
        copy = read_median(subset(h.points, seed), h, cands)
        row["copies_plan_m2"].append(None if copy is None else copy["plan_m2"])
        for c in cands:
            row["copies"][c.id].append(None if copy is None else copy["values"][c.id])
    spent = time.process_time() - began
    row["cpu_s"] = {c.id: spent for c in cands}  # the whole house, every candidate together
    return row


def moves(row: Mapping[str, Any], cid: str, key: str, *, same_building: bool) -> float | None:
    """The worst change of one quantity among a house's copies, as a share of the house's own
    value. With ``same_building`` only the copies whose cells are the house's own count (their
    plan area within :data:`OTHER_BUILDING`). ``None`` when no copy counts or none has it."""
    own = row["own"][cid][key]
    if own is None or own <= 0:
        return None
    worst: float | None = None
    for plan, copy in zip(row["copies_plan_m2"], row["copies"][cid], strict=True):
        if copy is None or plan is None:
            continue
        if same_building and abs(plan - row["plan_m2"]) > OTHER_BUILDING * row["plan_m2"]:
            continue
        got = copy[key]
        change = 1.0 if got is None else abs(got - own) / own
        worst = change if worst is None else max(worst, change)
    return worst


def steady_table(
    houses: Mapping[str, Mapping[str, Any]], cands: Sequence[Candidate], *, same_building: bool
) -> list[dict[str, Any]]:
    rows = []
    for c in cands:
        row: dict[str, Any] = {"candidate": c.id, "name": c.name}
        for key in STEADY_KEYS:
            got = {
                name: m
                for name, h in houses.items()
                if (m := moves(h, c.id, key, same_building=same_building)) is not None
            }
            values = sorted(got.values())
            row[key] = {
                "n": len(values),
                "median_pct": 100 * statistics.median(values) if values else math.nan,
                "p90_pct": 100 * float(np.percentile(values, 90)) if values else math.nan,
                "over_2": sum(v > 0.02 for v in values),
                "over_5": sum(v > 0.05 for v in values),
                "over_10": sum(v > 0.10 for v in values),
                "over_10_houses": sorted(n for n, v in got.items() if v > 0.10),
            }
        moved = [
            v
            for h in houses.values()
            for v, plan in zip(h["ring_moved_m"][c.id], h["copies_plan_m2"], strict=True)
            if v is not None
            and plan is not None
            and (not same_building or abs(plan - h["plan_m2"]) <= OTHER_BUILDING * h["plan_m2"])
        ]
        if BASELINE in next(iter(houses.values()))["own"]:
            mine, todays = (
                {
                    name: m
                    for name, h in houses.items()
                    if (m := moves(h, cid, "roof_perimeter_m", same_building=same_building))
                    is not None
                }
                for cid in (c.id, BASELINE)
            )
            both = sorted(set(mine) & set(todays))
            row["against_today"] = {
                "n": len(both),
                "only_this_over_5": sorted(n for n in both if mine[n] > 0.05 >= todays[n]),
                "only_today_over_5": sorted(n for n in both if todays[n] > 0.05 >= mine[n]),
                "both_over_5": sorted(n for n in both if mine[n] > 0.05 and todays[n] > 0.05),
                "steadier": sum(mine[n] < todays[n] for n in both),
                "less_steady": sum(mine[n] > todays[n] for n in both),
                "mean_pct": 100 * _mean([mine[n] for n in both]),
                "today_mean_pct": 100 * _mean([todays[n] for n in both]),
                "difference": oe.paired(
                    [100 * todays[n] for n in both], [100 * mine[n] for n in both]
                ),
            }
        row["ring_moved_mean_m"] = _mean(moved)
        row["ring_moved_p90_m"] = float(np.percentile(moved, 90)) if moved else math.nan
        row["copies"] = len(moved)
        row["cpu_s_median"] = statistics.median(h["cpu_s"][c.id] for h in houses.values())
        row["cpu_s_worst"] = max(h["cpu_s"][c.id] for h in houses.values())
        rows.append(row)
    return rows


# ------------------------------------------------------------------ drafts


def draft_row(h: House, cands: Sequence[Candidate]) -> dict[str, Any] | None:
    """One coverage house: every candidate's quantities, its look, and its overlap with the
    footprint on record."""
    b = build(h.points, h.lon, h.lat, h.box)
    if b is None:
        return None
    rings = draw(b, cands)
    return {
        "plan_m2": b.plan_m2,
        "spacing_m": b.spacing,
        "density": b.density,
        "roof_points": len(b.roof_xy),
        "classification": b.classification,
        "reaches_box_edge": b.shell.reaches_box_edge,
        "shell_code": b.shell.code,
        "reference": h.reference,
        "rings": {cid: ring for cid, (ring, _) in rings.items()},
        "cpu_s": {cid: sec for cid, (_, sec) in rings.items()},
        "quantities": {cid: quantities(b, ring) for cid, (ring, _) in rings.items()},
        "look": {cid: look(ring) for cid, (ring, _) in rings.items()},
        "overlap": {
            cid: (oe.iou(ring, h.reference) if len(h.reference) >= 3 else None)
            for cid, (ring, _) in rings.items()
        },
    }


DRAFT_KEYS: Final = ("roof_m2", "perimeter_m", "wall_face_m2", "gutter_m", "eave_main_m")


def drafts_table(
    houses: Mapping[str, Mapping[str, Any]], cands: Sequence[Candidate], baseline: str = BASELINE
) -> list[dict[str, Any]]:
    rows = []
    for c in cands:
        row: dict[str, Any] = {"candidate": c.id, "name": c.name, "houses": len(houses)}
        for key in DRAFT_KEYS:
            change, lost, gained = [], [], []
            for name, h in houses.items():
                got, base = h["quantities"][c.id][key], h["quantities"][baseline][key]
                if base is None and got is None:
                    continue
                if got is None:
                    lost.append(name)
                elif base is None:
                    gained.append(name)
                elif base > 0:
                    change.append((got - base) / base * 100.0)
            mag = sorted(abs(v) for v in change)
            row[key] = {
                "n": len(change),
                "signed_median_pct": statistics.median(change) if change else math.nan,
                "abs_median_pct": statistics.median(mag) if mag else math.nan,
                "abs_p90_pct": float(np.percentile(mag, 90)) if mag else math.nan,
                "over_10": sum(v > 10 for v in mag),
                "over_20": sum(v > 20 for v in mag),
                "lost": lost,
                "gained": gained,
            }
        look_keys = ("corners", "right_angle_share", "edges_under_1m")
        for key in look_keys:
            row[key] = _mean([h["look"][c.id][key] for h in houses.values()])
        overlaps = [
            (h["overlap"][c.id], h["overlap"][baseline])
            for h in houses.values()
            if h["overlap"][c.id] is not None
        ]
        row["overlap_mean"] = _mean([o[0] for o in overlaps])
        if c.id != baseline and overlaps:
            row["overlap_vs_today"] = oe.paired([o[1] for o in overlaps], [o[0] for o in overlaps])
        row["cpu_s_median"] = statistics.median(h["cpu_s"][c.id] for h in houses.values())
        row["cpu_s_worst"] = max(h["cpu_s"][c.id] for h in houses.values())
        rows.append(row)
    return rows


# ------------------------------------------------------------------ pictures


COLOURS: Final = {
    "reference": (255, 230, 0),
    BASELINE: (255, 90, 90),
}
OTHERS: Final = ((60, 160, 255), (90, 230, 120), (230, 120, 255))


def picture(
    h: House,
    rings: Mapping[str, Ring],
    path: Path,
    *,
    px: int = 14,
    margin_m: float = 6.0,
    roof_xy: Array | None = None,
) -> None:
    """One house: the points by height above the ground (the roof's own points brighter),
    the reference (yellow), today's outline (red) and up to three other rings, cropped to the
    rings plus ``margin_m``. One panel per ring beside one with them all."""
    from PIL import Image, ImageDraw

    k = math.cos(math.radians(h.lat))
    shift = datum.lidar_shift_m(h.lat, h.lon)
    from basis.geo.geometry import to_mercator

    cx, cy = to_mercator(h.lon, h.lat)
    e = (h.points.x - cx) * k + shift[0]
    n = (h.points.y - cy) * k + shift[1]
    every = [p for ring in [*rings.values(), h.reference] for p in ring]
    lo = np.min(np.asarray(every), axis=0) - margin_m
    hi = np.max(np.asarray(every), axis=0) + margin_m
    width, height = int((hi[0] - lo[0]) * px), int((hi[1] - lo[1]) * px)
    keep = (e >= lo[0]) & (e < hi[0]) & (n >= lo[1]) & (n < hi[1])
    z, cls = h.points.z[keep], h.points.cls[keep]
    ground = float(np.median(z[cls == 2])) if (cls == 2).any() else float(np.percentile(z, 5))
    tall = np.clip((z - ground) / 10.0, 0, 1)
    rgb = np.stack([40 + 90 * tall, 40 + 90 * tall, 50 + 110 * tall], axis=1)
    rgb[cls == 2] = (45, 45, 45)
    col = np.clip(((e[keep] - lo[0]) * px).astype(int), 0, width - 1)
    row = np.clip(((hi[1] - n[keep]) * px).astype(int), 0, height - 1)
    base = np.zeros((height, width, 3), dtype=np.uint8)
    for dx in (0, 1):
        for dy in (0, 1):
            base[np.clip(row + dy, 0, height - 1), np.clip(col + dx, 0, width - 1)] = rgb
    if roof_xy is not None and len(roof_xy):
        rc = np.clip(((roof_xy[:, 0] - lo[0]) * px).astype(int), 0, width - 2)
        rr = np.clip(((hi[1] - roof_xy[:, 1]) * px).astype(int), 0, height - 2)
        for dx in (0, 1):
            for dy in (0, 1):
                base[rr + dy, rc + dx] = (235, 235, 235)

    def panel(names: Sequence[str], title: str) -> Any:
        im = Image.fromarray(base.copy())
        d = ImageDraw.Draw(im)

        def poly(ring: Ring, colour: tuple[int, int, int], w: int) -> None:
            q = [((x - lo[0]) * px, (hi[1] - y) * px) for x, y in ring]
            d.line([*q, q[0]], fill=colour, width=w)
            for x, y in q:
                d.ellipse([x - 3, y - 3, x + 3, y + 3], outline=colour)

        if len(h.reference) >= 3:
            poly(h.reference, COLOURS["reference"], 2)
        for name in names:
            poly(rings[name], colour_of(name, list(rings)), 3)
        d.rectangle([0, 0, width, 18], fill=(0, 0, 0))
        d.text((4, 3), title, fill="white")
        return im

    names = list(rings)
    panels = [panel([name], f"{h.id}  {name}: {len(rings[name])} corners") for name in names]
    w = sum(p.width for p in panels) + 6 * (len(panels) - 1)
    sheet = Image.new("RGB", (w, height), (255, 255, 255))
    x = 0
    for p in panels:
        sheet.paste(p, (x, 0))
        x += p.width + 6
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)


def colour_of(name: str, names: Sequence[str]) -> tuple[int, int, int]:
    if name == BASELINE:
        return COLOURS[BASELINE]
    others = [n for n in names if n != BASELINE]
    return OTHERS[others.index(name) % len(OTHERS)]


# ------------------------------------------------------------------ the report


def _f(v: Any, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return f"{v:.{digits}f}"


def _pm(d: Mapping[str, float] | None, digits: int = 3) -> str:
    if not d:
        return ""
    return f"{d['mean']:+.{digits}f} (+-{d['ci95']:.{digits}f})"


def render_fairfax(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Outline | IoU mean / median / worst | Boundary distance, mean (m) | Hausdorff, mean "
        "(m) | Edge offset, median (m) | Area signed / abs % | Perimeter signed / abs % | Long "
        "side signed / abs % | Corners (the county's) | Right angles | Edges under 1 m | IoU "
        "against today's (95 %) | Better / worse | CPU s |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        vs = r.get("vs_today")
        out.append(
            f"| `{r['candidate']}` {r['name']} | {_f(r['iou_mean'], 3)} / "
            f"{_f(r['iou_median'], 3)} / {_f(r['iou_worst'], 3)} | {_f(r['dist_mean_m'])} | "
            f"{_f(r['hausdorff_mean_m'])} | {r['edge_offset_median_m']:+.2f} | "
            f"{r['area_signed_pct']:+.1f} / {_f(r['area_abs_pct'], 1)} | "
            f"{r['perimeter_signed_pct']:+.1f} / {_f(r['perimeter_abs_pct'], 1)} | "
            f"{r['long_side_signed_pct']:+.1f} / {_f(r['long_side_abs_pct'], 1)} | "
            f"{_f(r['corners'], 1)} ({_f(r['truth_corners'], 1)}) | "
            f"{_f(100 * r['right_angle_share'], 0)} % | {_f(r['edges_under_1m'], 1)} | "
            f"{_pm(vs['iou']) if vs else 'baseline'} | "
            f"{(str(r['better']) + ' / ' + str(len(r['worse']))) if vs else ''} | "
            f"{r['cpu_s_median']:.4f} |"
        )
    return "\n".join(out)


def render_habs(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Outline | Quantity | n | Signed % | Abs % | Worst abs % | Abs less today's (95 %) | "
        "Per house, signed % |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        per = ", ".join(f"{k} {v:+.1f}" for k, v in r["per_house_pct"].items())
        out.append(
            f"| `{r['candidate']}` | {r['quantity']} | {r['n']} | {r['signed_pct']:+.1f} | "
            f"{_f(r['abs_pct'], 1)} | {_f(r['worst_abs_pct'], 1)} | "
            f"{_pm(r.get('abs_vs_today'), 1)} | {per} |"
        )
    return "\n".join(out)


def render_steady(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Outline | Roof perimeter: median % / houses over 2 % / 5 % / 10 % | Roof area: the "
        "same | Wall perimeter: the same | Gutter: the same | Perimeter, mean worst move % "
        "(today's; difference, 95 %) | Over 5 %: only this / only today's / both | Ring moved, "
        "mean / 90th (m) | CPU s median / worst |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        cells = []
        for key in STEADY_KEYS:
            v = r[key]
            cells.append(
                f"{_f(v['median_pct'])} / {v['over_2']} / {v['over_5']} / {v['over_10']} "
                f"(n {v['n']})"
            )
        t = r.get("against_today")
        mean = (
            ""
            if t is None
            else f"{_f(t['mean_pct'])} ({_f(t['today_mean_pct'])}; {_pm(t['difference'], 2)})"
        )
        tail = (
            ""
            if t is None
            else f"{len(t['only_this_over_5'])} / {len(t['only_today_over_5'])} / "
            f"{len(t['both_over_5'])}"
        )
        out.append(
            f"| `{r['candidate']}` {r['name']} | {cells[0]} | {cells[1]} | {cells[2]} | "
            f"{cells[3]} | {mean} | {tail} | {_f(r['ring_moved_mean_m'])} / "
            f"{_f(r['ring_moved_p90_m'])} | {r['cpu_s_median']:.4f} / {r['cpu_s_worst']:.3f} |"
        )
    return "\n".join(out)


def render_turns(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| The building's direction from | Houses | Worst turn between copies: median (deg) | "
        "90th | Over 2 deg | Over 5 | Over 10 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['estimate']} | {r['n']} | {_f(r['median_deg'])} | {_f(r['p90_deg'])} | "
            f"{r['over_2']} | {r['over_5']} | {r['over_10']} |"
        )
    return "\n".join(out)


def render_drafts(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Outline | Roof row: median change signed / abs %, over 10 % / 20 % | Wall length: the "
        "same | Wall face (one read of the height): the same | Gutter: the same | Rows lost / "
        "gained (walls, gutter) | Corners | Right angles | Edges under 1 m | Overlap with the "
        "footprint on record, against today's (95 %) | CPU s median / worst |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        cells = []
        for key in ("roof_m2", "perimeter_m", "wall_face_m2", "gutter_m"):
            v = r[key]
            cells.append(
                f"{v['signed_median_pct']:+.1f} / {_f(v['abs_median_pct'], 1)}, "
                f"{v['over_10']} / {v['over_20']}"
            )
        lost = f"{len(r['perimeter_m']['lost'])} / {len(r['perimeter_m']['gained'])}, "
        lost += f"{len(r['gutter_m']['lost'])} / {len(r['gutter_m']['gained'])}"
        out.append(
            f"| `{r['candidate']}` {r['name']} | {cells[0]} | {cells[1]} | {cells[2]} | "
            f"{cells[3]} | {lost} | {_f(r['corners'], 1)} | "
            f"{_f(100 * r['right_angle_share'], 0)} % | {_f(r['edges_under_1m'], 1)} | "
            f"{_f(r['overlap_mean'], 3)} {_pm(r.get('overlap_vs_today'))} | "
            f"{r['cpu_s_median']:.4f} / {r['cpu_s_worst']:.3f} |"
        )
    return "\n".join(out)


def render_directions(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| The building's direction from | n | None | Mean error (deg) | Median | Worst | Within "
        "2 deg |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['estimate']} | {r['n']} | {r['none']} | {_f(r['mean_deg'], 1)} | "
            f"{_f(r['median_deg'], 1)} | {_f(r['worst_deg'], 1)} | {r['within_2_deg']} |"
        )
    return "\n".join(out)


# ------------------------------------------------------------------ command line


def _data() -> Path:
    return Path(os.environ.get("BASIS_EVAL_DATA_DIR", str(Path.home() / "basis-eval-data")))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = _data()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "stage", choices=("shape", "sweep", "steady", "reads", "drafts", "product", "pictures")
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--from", dest="run", type=Path, help="a coverage run's folder")
    parser.add_argument("--fairfax", type=Path, default=data / "site_truth" / "lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    parser.add_argument("--habs", type=Path, default=data / "measure_truth" / "geo")
    parser.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    parser.add_argument("--houses", default="", help="names, comma separated (default: all)")
    parser.add_argument("--only", default="", help="candidate ids, comma separated")
    parser.add_argument("--part", default="", help="k/n: every n-th house from the k-th")
    parser.add_argument("--sweep", action="store_true", help="steady: the settings' sweep")
    parser.add_argument(
        "--drafted",
        type=Path,
        help="a setups.json of evals.lidar_setups: only the houses its --label setup drafts",
    )
    parser.add_argument("--label", default="old classes", help="the setup --drafted reads")
    parser.add_argument(
        "--structures",
        type=Path,
        help="product: the footprints on record a run of evals.lidar_setups kept",
    )
    parser.add_argument(
        "--set",
        dest="which",
        choices=("coverage", "fairfax", "habs"),
        default="coverage",
        help="pictures: which houses",
    )
    parser.add_argument(
        "--outlines",
        default=",".join(PRODUCT_OUTLINES),
        help="product: the two GEO_LIDAR_OUTLINE values compared, today's first",
    )
    parser.add_argument(
        "--keep",
        choices=("off", "larger"),
        default="off",
        help="product: GEO_SHELL_KEEP (default: section 139's run; larger: the product's now)",
    )
    parser.add_argument(
        "--wall-planes",
        choices=("keep", "drop"),
        default="drop",
        help="GEO_SHELL_WALL_PLANES (default: the product's; keep: section 139's recorded run)",
    )
    return parser.parse_args(argv)


def _chosen(args: argparse.Namespace, cands: Sequence[Candidate]) -> list[Candidate]:
    only = [s.strip() for s in args.only.split(",") if s.strip()]
    if not only:
        return list(cands)
    by = {c.id: c for c in cands}
    missing = [s for s in only if s not in by]
    if missing:
        raise SystemExit(f"no candidate {missing}; there are {sorted(by)}")
    return [by[BASELINE], *(by[s] for s in only if s != BASELINE)]


def _names(args: argparse.Namespace) -> list[str] | None:
    names = [s.strip() for s in args.houses.split(",") if s.strip()]
    if args.drafted is not None:
        houses = json.loads(args.drafted.read_text(encoding="utf-8"))["houses"]
        drafted = sorted(n for n, by in houses.items() if (by.get(args.label) or {}).get("labels"))
        names = [n for n in drafted if not names or n in names]
    return names or None


def _part(args: argparse.Namespace, houses: Sequence[House]) -> list[House]:
    if not args.part:
        return list(houses)
    k, n = (int(v) for v in args.part.split("/"))
    return [h for i, h in enumerate(houses) if i % n == k]


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    global _wall_planes, _outlines, _keep
    args = parse_args(argv)
    outlines = tuple(s.strip() for s in args.outlines.split(",") if s.strip())
    if len(outlines) != 2 or any(o not in ("grid", "alpha", "fitted", "squared") for o in outlines):
        raise SystemExit("--outlines takes two of grid, alpha, fitted, squared")
    saved = (_wall_planes, _outlines, _keep)
    _wall_planes, _keep = args.wall_planes, args.keep
    _outlines = cast(tuple[lidar.OutlineMethod, ...], outlines)
    try:
        return _stages(args)
    finally:
        _wall_planes, _outlines, _keep = saved


def _stages(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    swept = args.stage == "sweep" or args.sweep
    if swept:
        cands = _chosen(args, (candidates()[0], *sweep(), *squared_sweep()))
    elif args.only:  # the squared outline's settings can be named in any stage
        cands = _chosen(args, (*candidates(), *squared_sweep()[1:]))
    else:
        cands = list(candidates())
    suffix = f"_{args.part.replace('/', 'of')}" if args.part else ""
    if args.stage in ("shape", "sweep"):
        name = args.stage
        fairfax, left = score_fairfax(list(fairfax_houses(args.fairfax, args.fairfax_truth)), cands)
        habs = score_habs(list(habs_houses(args.habs, args.habs_truth)), cands)
        base = BASELINE
        doc: dict[str, Any] = {
            "settings": {**SETTINGS, "wall_planes": _wall_planes, "datum": "nad83"},
            "candidates": [{"id": c.id, "name": c.name, "product": c.product} for c in cands],
            "fairfax": fairfax,
            "fairfax_left_out": left,
            "habs": habs,
            "fairfax_table": fairfax_table(fairfax, cands, base),
            "habs_table": habs_table(habs, cands, base),
            "direction_table": direction_table(fairfax),
        }
        _write(args.out / f"{name}.json", doc)
        text = (
            f"# Roof outline: shape ({name})\n\n## County roof outlines ({len(fairfax)} houses)\n\n"
            + render_fairfax(doc["fairfax_table"])
            + "\n\nLeft out: "
            + (", ".join(f"{x['id']} ({x['why']})" for x in left) or "none")
            + "\n\n## The building's direction against the county outline's\n\n"
            + render_directions(doc["direction_table"])
            + f"\n\n## Measured houses ({len(habs)})\n\n"
            + render_habs(doc["habs_table"])
            + "\n"
        )
        (args.out / f"{name}.md").write_text(text, encoding="utf-8")
        print(text)
        return 0
    if args.stage == "product":
        done: dict[str, Any] = {"coverage": {}, "habs": {}}
        if not args.part or args.part.startswith("0/"):  # the measured houses, once
            for house in mt.load_all(args.habs_truth):
                sub = args.habs / house.id
                if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
                    continue
                pin = (house.location.lon, house.location.lat)
                done["habs"][house.id] = {
                    "rows": product_rows(sub, pin, None),
                    "truths": {k: v.value for k, v in mt.truths(house).items()},
                }
                print(house.id, flush=True)
        if args.run is not None:
            kept = (
                {}
                if args.structures is None
                else json.loads(args.structures.read_text(encoding="utf-8"))
            )
            wanted = _names(args)
            subs = [
                sub
                for sub in sorted((args.run / "houses").iterdir())
                if (sub / "points.npz").is_file() and (wanted is None or sub.name in wanted)
            ]
            if args.part:
                k, n = (int(v) for v in args.part.split("/"))
                subs = [sub for i, sub in enumerate(subs) if i % n == k]
            for sub in subs:
                house_doc = json.loads((sub / "house.json").read_text(encoding="utf-8"))
                pin = (float(house_doc["pin"][0]), float(house_doc["pin"][1]))
                done["coverage"][sub.name] = product_rows(sub, pin, kept.get(sub.name))
                print(sub.name, flush=True)
        _write(args.out / f"product{suffix}.json", done)
        return 0
    if args.stage == "pictures" and args.which != "coverage":
        names = _names(args)
        found = (
            fairfax_houses(args.fairfax, args.fairfax_truth)
            if args.which == "fairfax"
            else habs_houses(args.habs, args.habs_truth)
        )
        houses = _part(args, [h for h in found if names is None or h.id in names])
    elif args.run is None:
        raise SystemExit("--from RUN is needed for this stage")
    else:
        houses = _part(args, list(coverage_houses(args.run, _names(args))))
    if args.stage == "steady":
        rows: dict[str, Any] = {}
        for h in houses:
            got = steadiness(h, cands)
            if got is not None:
                rows[h.id] = got
                print(h.id, got["plan_m2"], got["copies_plan_m2"], flush=True)
        _write(args.out / f"{'settings_' if args.sweep else ''}steady{suffix}.json", rows)
        return 0
    if args.stage == "reads":
        rows = {}
        for h in houses:
            got = reads_steadiness(h, cands)
            if got is not None:
                rows[h.id] = got
                print(h.id, got["plan_m2"], got["copies_plan_m2"], flush=True)
        _write(args.out / f"reads{suffix}.json", rows)
        return 0
    if args.stage == "drafts":
        rows = {}
        for h in houses:
            got = draft_row(h, cands)
            if got is not None:
                rows[h.id] = got
                print(h.id, got["plan_m2"], flush=True)
        _write(args.out / f"drafts{suffix}.json", rows)
        return 0
    for h in houses:  # pictures
        b = build(h.points, h.lon, h.lat, h.box)
        if b is None:
            print(h.id, "no outline", file=sys.stderr)
            continue
        rings = {cid: ring for cid, (ring, _) in draw(b, cands).items()}
        picture(h, rings, args.out / "pictures" / args.which / f"{h.id}.png", roof_xy=b.roof_xy)
        print(h.id, flush=True)
    return 0


def summarize(out: Path) -> dict[str, Any]:
    """The tables of a finished run, from its stage files (``steady*.json`` and
    ``drafts*.json`` may be in parts), written beside them as ``summary.json`` and ``.md``."""
    global _outlines, _keep
    known = {c.id: c for c in (*sweep(), *candidates(), *squared_sweep())}
    doc: dict[str, Any] = {}
    text = ["# Roof outline: steadiness and drafts\n"]
    steady: dict[str, Any] = {}
    for path in sorted(out.glob("steady*.json")):
        steady.update(json.loads(path.read_text(encoding="utf-8")))
    if steady:
        ids = [k for k in next(iter(steady.values()))["own"] if k in known]
        present = [known[k] for k in ids if all(k in h["own"] for h in steady.values())]
        doc["steady_houses"] = len(steady)
        doc["other_building_copies"] = {
            name: gone
            for name, h in steady.items()
            if (
                gone := [
                    k
                    for k, plan in enumerate(h["copies_plan_m2"])
                    if plan is None or abs(plan - h["plan_m2"]) > OTHER_BUILDING * h["plan_m2"]
                ]
            )
        }
        for same in (False, True):
            key = "steady_same_building" if same else "steady_every_copy"
            doc[key] = steady_table(steady, present, same_building=same)
            text.append(
                f"\n## Steadiness, {len(steady)} houses, "
                + ("copies whose building is the same cells" if same else "every copy")
                + "\n\n"
                + render_steady(doc[key])
                + "\n"
            )
        if all("directions_deg" in h for h in steady.values()):
            doc["turns"] = turn_table(steady)
            text.append(
                "\n## The building's direction between copies of the same cells\n\n"
                + render_turns(doc["turns"])
                + "\n"
            )
    settings: dict[str, Any] = {}
    for path in sorted(out.glob("settings_steady*.json")):
        settings.update(json.loads(path.read_text(encoding="utf-8")))
    if settings:
        ids = [k for k in next(iter(settings.values()))["own"] if k in known]
        doc["settings_steady"] = steady_table(settings, [known[k] for k in ids], same_building=True)
        text.append(
            f"\n## The fitted outline's settings: steadiness, {len(settings)} houses, copies "
            "whose building is the same cells\n\n" + render_steady(doc["settings_steady"]) + "\n"
        )
    reads: dict[str, Any] = {}
    for path in sorted(out.glob("reads*.json")):
        reads.update(json.loads(path.read_text(encoding="utf-8")))
    if reads:
        ids = [k for k in next(iter(reads.values()))["own"] if k in known]
        doc["reads_houses"] = len(reads)
        doc["reads_steady"] = steady_table(reads, [known[k] for k in ids], same_building=True)
        text.append(
            f"\n## Steadiness of the median of {shell.REREADS} re-reads, {len(reads)} houses, "
            "copies whose building is the same cells\n\n"
            + render_steady(doc["reads_steady"])
            + "\n"
        )
    drafts: dict[str, Any] = {}
    for path in sorted(out.glob("drafts*.json")):
        drafts.update(json.loads(path.read_text(encoding="utf-8")))
    if drafts:
        ids = [k for k in next(iter(drafts.values()))["rings"] if k in known]
        present = [known[k] for k in ids if all(k in h["rings"] for h in drafts.values())]
        doc["drafts_houses"] = len(drafts)
        doc["drafts"] = drafts_table(drafts, present)
        text.append(
            f"\n## Drafted quantities against today's outline's, {len(drafts)} houses\n\n"
            + render_drafts(doc["drafts"])
            + "\n"
        )
    product: dict[str, Any] = {"coverage": {}, "habs": {}}
    for path in sorted(out.glob("product*.json")):
        part = json.loads(path.read_text(encoding="utf-8"))
        product["coverage"].update(part["coverage"])
        product["habs"].update(part["habs"])
    # The outlines the stage compared, from the rows' own names (``GEO_LIDAR_OUTLINE=...``;
    # the files keep them sorted), today's first.
    names: dict[str, None] = {}
    for rows in [*product["coverage"].values(), *(h["rows"] for h in product["habs"].values())]:
        names.update(dict.fromkeys(rows))
    saved = (_outlines, _keep)
    if names:
        hows = [n.split("=", 1)[1] for n in names]
        _outlines = cast(
            tuple[lidar.OutlineMethod, ...], tuple(sorted(hows, key=lambda h: h != BASELINE))
        )
    if product["coverage"]:
        doc["product_houses"] = len(product["coverage"])
        doc["product"] = product_table(product["coverage"])
        text.append(
            f"\n## The product's drafts with the {_outlines[-1]} outline against today's, "
            f"{len(product['coverage'])} houses (nine re-reads of the wall height)\n\n"
            + render_product(doc["product"])
            + "\n"
        )
    if product["habs"]:
        doc["product_habs"] = product_habs_table(product["habs"])
        text.append(
            f"\n## The product's drafts against the measured drawings, "
            f"{len(product['habs'])} houses\n\n" + render_product_habs(doc["product_habs"]) + "\n"
        )
    _outlines, _keep = saved
    _write(out / "summary.json", doc)
    (out / "summary.md").write_text("".join(text), encoding="utf-8")
    return doc


def run(argv: Sequence[str] | None = None) -> int:
    """``main`` with the ``report`` stage and the eval-run record."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "report":
        parser = argparse.ArgumentParser()
        parser.add_argument("stage")
        parser.add_argument("--out", type=Path, required=True)
        args = parser.parse_args(argv)
        rec = record.EvalRun.begin(
            args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
        )
        doc = summarize(args.out)
        keys = ("steady_houses", "reads_houses", "drafts_houses", "product_houses")
        rec.finish({k: doc.get(k) for k in keys})
        print((args.out / "summary.md").read_text(encoding="utf-8"))
        return 0
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(run())
