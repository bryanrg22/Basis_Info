"""``python -m evals.side_eaves``: can each side of the drafted outline get its own eave height
from the stored lidar? (EVAL_REPORT 199). A measurement; nothing here is in the product.

**The question.** The shell gives a building one wall height: its main eave above the ground
(:func:`basis.geo.shell.main_eave`). Section 153 gave each side its own ground; the eave is
still the building's one. A wall under a lower roof (a one-storey wing, a porch) is then sized
with the main block's eave, and that height is the ruler a ground photo of the wall is sized by
(sections 152, 186, 187). This harness reads, per side of the outline, several candidate eave
heights from the same stored points and scores each against walls whose grade-to-eave height
was measured another way.

**The candidates** (:data:`OWN`; :func:`side_values`). A side is the outline's edges whose
outward normal is within 45 degrees of the side's own (:func:`basis.geo.facade.sides`).

* ``building``: today's one main eave.
* ``edges_median``, ``edges_main``, ``edges_long``, ``edges_low``: from the heights the shell
  already gives each eave edge (its roof planes met at the edge): the side's median by length;
  the highest level holding a quarter of the side's eave length (the building's own rule, one
  side at a time); the level with the most length; the lowest level holding a quarter.
* ``runs_long``, ``runs_low``: the same two choices over eave *runs*: the planes' height at the
  outline read metre by metre along the side (:func:`runs`), so two eaves that run on along one
  straight outline edge, which the shell gives one height, are two levels.
* ``strip_low``: the 5th percentile of the building's roof returns within 1 m inside the side.
* ``first_pct``: the 10th percentile of the first returns over the same strip, whatever their
  class (no classification and no plane fit).
* ``plane_edge``: the roof plane holding most of the points along the side, where it meets the
  side's edges.
* ``gable_apart``: ``edges_long`` where at least half the side's length is eave; on a gable end
  (mostly rake) the height its rakes come down to at their lower ends, since a rake has no one
  eave.

Each is scored always-on and as a rule (``..., other level only``): the side's own eave only
when it is a level apart from the building's (:data:`basis.geo.shell.LEVEL_GAP_M`), as section
153's rule keeps the building's ground where a side's differs by noise. Every setup then takes
section 153's ground rule unchanged (:func:`basis.geo.facade.side_height_m`), so the comparison
is of the eave alone.

**The truth** (:func:`truth_walls`): only walls measured another way. The transcribed facades
(:mod:`evals.measure_facade_truth`), this section's walls read from the same measured drawings
(``fixtures/side_eaves/walls_v1.json``: the walls under a lower eave, and main walls on sides
no facade was transcribed for) and section 145's street-measured walls. Houses fall in a
development or a held-out half by :func:`half`; the held-out half is read only after ``freeze``
has written :data:`RULE` and the commit.

**Stages.** ``walls --half dev|heldout`` (the truth walls of one half), ``population`` (every
stored house of the coverage run: how many sides each candidate changes, by how much, how many
it refuses, the seconds a house), ``freeze``, ``report`` (the tables and the frozen adopt rule
over a development run, a held-out run and a population run), ``compare`` (two runs are the
same but for their seconds). Reads stored points only: no network, no paid call.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.config import Settings
from basis.geo import datum, lidar, shell, structures
from basis.geo import facade as fc
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import measure_facade_truth as ft
from evals import measure_points, record
from evals import measure_truth as mt
from evals import wall_grades as wg

COMPONENT: Final = "side_eaves"
VERSION: Final = "v1"
M_FT: Final = 3.280839895
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
HABS_POINTS: Final = DATA / "measure_truth" / "geo"
STREET_RUN: Final = DATA / "verification" / "street_measure" / "v1" / "measure_2026-12-15" / "run1"
WALLS: Final = Path(__file__).parent / "fixtures" / "side_eaves" / "walls_v1.json"

#: An edge belongs to the side whose outward normal is nearest its own, within this.
SIDE_FACING_DEG: Final = 45.0
#: The strip inside a side that the point candidates read, and how far outside the outline a
#: return still counts (the shell's own edge band allows the same quarter metre).
STRIP_M: Final = 1.0
STRIP_OUT_M: Final = 0.25
STRIP_LOW_PCT: Final = float(lidar.EAVE_PERCENTILE)
FIRST_PCT: Final = 10.0
MIN_POINTS: Final = shell.MIN_PLANE_POINTS
#: An eave run is read in steps this long along the outline, from at least this many returns
#: whose plane drains over the edge.
RUN_STEP_M: Final = 1.0
RUN_MIN_POINTS: Final = 3
#: A side is a gable end when less than this share of its length is eave.
GABLE_EAVE_SHARE: Final = 0.5
OWN: Final = (
    "edges_median",
    "edges_main",
    "edges_long",
    "edges_low",
    "runs_long",
    "runs_low",
    "strip_low",
    "first_pct",
    "plane_edge",
    "gable_apart",
)
BUILDING: Final = "building"
OTHER_LEVEL: Final = ", other level only"
#: The gaps a side's own eave must be from the building's before it is used: always, and only
#: when it is another level.
GAPS_M: Final = (0.0, shell.LEVEL_GAP_M)
PARTS: Final = ("main", "lower", "gable")
HALVES: Final = ("dev", "heldout")
#: A level house: a side's own eave within this of the building's is the same eave.
SAME_EAVE_M: Final = 0.30

#: Everything the held-out half is scored with, frozen by ``freeze``.
RULE: Final[dict[str, Any]] = {
    "candidates": [BUILDING, *OWN],
    "gaps_m": list(GAPS_M),
    "side_facing_deg": SIDE_FACING_DEG,
    "strip_m": [STRIP_OUT_M, STRIP_M],
    "strip_low_pct": STRIP_LOW_PCT,
    "first_pct": FIRST_PCT,
    "min_points": MIN_POINTS,
    "run_step_m": RUN_STEP_M,
    "run_min_points": RUN_MIN_POINTS,
    "gable_eave_share": GABLE_EAVE_SHARE,
    "level_gap_m": shell.LEVEL_GAP_M,
    "level_share": shell.MAIN_LEVEL_SHARE,
    "ground": "section 153's rule on every setup: basis.geo.facade.side_height_m",
    "derive": "the product's: the squared outline, kept to the footprint on record, the datum "
    "shift (evals.draft_shape_check.product_how, basis.geo.shell.derive_kept)",
    "split": "houses with a drawn wall under a lower eave or a drawn gable-end wall, and the "
    "other houses, each sorted by id: the first, third, ... to dev; the second, fourth, ... to "
    "heldout",
    "truth": "measure_facades (grade to eave), fixtures/side_eaves/walls_v1.json, and section "
    "145's street heights from a method using no lidar ground, on the side the picture faces; "
    "a street wall is a lower wall where every drawn wall of that house and side is one",
    "adopt": {
        "lower": "every held-out wall under a lower eave within 10 % and closer than the "
        "building's one eave",
        "main": "on the held-out main walls a mean absolute error at most 1.0 point over the "
        "building's, and no wall more than 3.0 points worse",
        "level_houses": "on the population's one-level houses at least 95 % of the sides read "
        "within 0.30 m of the building's eave",
        "both_halves": "the lower and main tests hold on the development half too",
        "choice": "the first setup in the frozen order that passes all four; the edges "
        "candidates come first because the shell already computes their heights",
        "lower_pct": 10.0,
        "main_mean_points": 1.0,
        "main_wall_points": 3.0,
        "level_share": 0.95,
        "same_eave_m": SAME_EAVE_M,
    },
}

Planes = list[tuple[NDArray[np.float64], float]]


def rule_hash() -> str:
    return hashlib.sha256(json.dumps(RULE, sort_keys=True).encode()).hexdigest()


def setups() -> list[str]:
    """Every scored setup, in the frozen order: today's, then each candidate always and as a
    rule."""
    out = [BUILDING]
    for name in OWN:
        out += [name, name + OTHER_LEVEL]
    return out


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ what a side is read from


@dataclass(frozen=True, slots=True)
class Evidence:
    """What the candidates read, all in the shell's own frame (metres east and north of the
    pin; heights as elevations, ``ground`` the shell's one ground)."""

    edges: tuple[shell.Edge, ...]
    pts: NDArray[np.float64]  # the building's roof returns, N x 3
    plane_of: NDArray[np.int64]  # each one's roof plane, -1 for none
    planes: Planes
    ground: float
    first: NDArray[np.float64]  # first returns over the area, off the ground, M x 3
    eave_main_m: float


def evidence(
    points: shell.ShellPoints,
    box: Sequence[float],
    s: shell.Shell,
    seen: shell.Seen,
    how: Mapping[str, Any],
) -> Evidence | None:
    """The evidence for one derived shell: the points and planes :func:`shell.derive` worked
    on (``seen`` as it filled it, ``how`` the keywords it was called with), re-made the same
    way and checked against the shell's own edges. ``None``: no main eave to compare with."""
    if s.eave_main_m is None or s.ground_elevation_m is None or seen.building is None:
        return None
    assert seen.east is not None and seen.north is not None and seen.z is not None
    on = seen.building
    pts = np.column_stack([seen.east[on], seen.north[on], seen.z[on]])
    planes, plane_of = shell._planes_on(
        pts,
        int(how.get("plane_seed", shell.RANSAC_SEED)),
        how.get("wall_planes", "keep"),
        float(how.get("wall_angle_deg", shell.WALL_ANGLE_DEG)),
    )
    again = shell._classify_edges(
        list(s.roof_outline_m), pts, plane_of, planes, s.ground_elevation_m
    )
    if tuple(again) != s.edges:
        raise RuntimeError("the points re-made from what the shell saw do not give its edges")
    xmin, ymin, xmax, ymax = box
    inside = (points.x >= xmin) & (points.x <= xmax) & (points.y >= ymin) & (points.y <= ymax)
    rn = points.return_number[inside]
    cls = points.cls[inside]
    up = (rn == 1) & (cls != lidar.GROUND) & (seen.z - s.ground_elevation_m >= shell.MIN_HEIGHT_M)
    first = np.column_stack([seen.east[up], seen.north[up], seen.z[up]])
    return Evidence(s.edges, pts, plane_of, planes, s.ground_elevation_m, first, s.eave_main_m)


def bearing(edge: shell.Edge) -> float:
    """The compass bearing of an outline edge's outward normal (the ring runs
    counter-clockwise, as the shell draws it)."""
    dx, dy = edge.end[0] - edge.start[0], edge.end[1] - edge.start[1]
    return math.degrees(math.atan2(dy, -dx)) % 360.0


def side_of(edge: shell.Edge, sides: Sequence[tuple[str, float]]) -> str | None:
    """The side an edge belongs to: the nearest side's, within :data:`SIDE_FACING_DEG`."""
    if not sides or edge.length_m <= 0:
        return None
    way = bearing(edge)
    name, az = min(sides, key=lambda s: abs((s[1] - way + 180.0) % 360.0 - 180.0))
    return name if abs((az - way + 180.0) % 360.0 - 180.0) <= SIDE_FACING_DEG else None


def levels(pairs: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    """Eave heights grouped into levels as :func:`basis.geo.shell.main_eave` groups them (a gap
    over ``LEVEL_GAP_M`` starts a new level): each level's median by length and its length,
    lowest first. ``pairs`` are (height, length)."""
    ordered = sorted(pairs)
    if not ordered:
        return []
    groups: list[list[tuple[float, float]]] = [[ordered[0]]]
    for h, w in ordered[1:]:
        if h - groups[-1][-1][0] > shell.LEVEL_GAP_M:
            groups.append([])
        groups[-1].append((h, w))
    return [(shell._weighted_median(g), sum(w for _, w in g)) for g in groups]


def _band(
    xy: NDArray[np.float64], edge: shell.Edge, depth_m: float
) -> tuple[NDArray[np.bool_], NDArray[np.float64]]:
    """Which points lie along an edge, from :data:`STRIP_OUT_M` outside it to ``depth_m``
    inside, and each point's distance along the edge."""
    a = np.asarray(edge.start, dtype=np.float64)
    t = (np.asarray(edge.end, dtype=np.float64) - a) / edge.length_m
    outward = np.array([t[1], -t[0]])
    rel = xy - a
    along = rel @ t
    depth = -(rel @ outward)
    return (along >= 0) & (along <= edge.length_m) & (depth >= -STRIP_OUT_M) & (
        depth <= depth_m
    ), along


def _at(planes: Planes, q: NDArray[np.int64], xy: NDArray[np.float64]) -> NDArray[np.float64]:
    """Each point's plane ``q`` evaluated at ``xy`` (one row a point): the plane's elevation."""
    normals = np.array([planes[int(k)][0] for k in q])
    offsets = np.array([planes[int(k)][1] for k in q])
    return np.asarray((offsets - (normals[:, :2] * xy).sum(axis=1)) / normals[:, 2])


def side_values(
    ev: Evidence, sides: Sequence[tuple[str, float]]
) -> dict[str, dict[str, float | None]]:
    """Each side's eave height above the shell's ground under every candidate of
    :data:`OWN`; ``None`` where a candidate has nothing to read on that side."""
    out: dict[str, dict[str, float | None]] = {}
    mine: dict[str, list[shell.Edge]] = {name: [] for name, _ in sides}
    for e in ev.edges:
        name = side_of(e, sides)
        if name is not None:
            mine[name].append(e)
    for name, _ in sides:
        edges = mine[name]
        eaves = [(float(e.height_m), e.length_m) for e in edges if e.kind == "eave" and e.height_m]
        lv = levels(eaves)
        eave_len = sum(w for _, w in eaves)
        got: dict[str, float | None] = dict.fromkeys(OWN)
        if eaves:
            got["edges_median"] = shell._weighted_median(sorted(eaves))
            got["edges_main"] = shell.main_eave(edges)
            # The longest level; of two as long, the higher.
            got["edges_long"] = max(lv, key=lambda level: (level[1], level[0]))[0]
            got["edges_low"] = _low(lv)
        stepped = levels(runs(ev, edges))
        if stepped:
            got["runs_long"] = max(stepped, key=lambda level: (level[1], level[0]))[0]
            got["runs_low"] = _low(stepped)
        got["strip_low"] = _strip(ev.pts, edges, STRIP_LOW_PCT, ev.ground)
        got["first_pct"] = _strip(ev.first, edges, FIRST_PCT, ev.ground)
        got["plane_edge"] = _plane_edge(ev, edges)
        total = sum(e.length_m for e in edges)
        if eaves and total > 0 and eave_len >= GABLE_EAVE_SHARE * total:
            got["gable_apart"] = got["edges_long"]
        else:
            got["gable_apart"] = _rake_foot(ev, edges)
        out[name] = got
    return out


def _low(lv: Sequence[tuple[float, float]]) -> float:
    """The lowest level holding at least a quarter of the levels' length (the share the
    building's main eave needs), so a stub of low roof is not a side's eave."""
    total = sum(w for _, w in lv)
    enough = [h for h, w in lv if w >= shell.MAIN_LEVEL_SHARE * total]
    return enough[0] if enough else max(lv, key=lambda level: level[1])[0]


def runs(ev: Evidence, edges: Sequence[shell.Edge]) -> list[tuple[float, float]]:
    """A side's eave read in steps along its edges: for each :data:`RUN_STEP_M` of an edge,
    the returns in the shell's band whose plane drains over the edge (the shell's own test
    for an eave, one point at a time), where they are most of the step's planed returns and
    at least :data:`RUN_MIN_POINTS`; the step's height is their planes' median where they meet
    the edge, above the ground. ``(height, length)`` a step."""
    out: list[tuple[float, float]] = []
    cos45 = math.cos(math.radians(45.0))
    for e in edges:
        band, along = _band(ev.pts[:, :2], e, shell.EDGE_BAND_M)
        band &= ev.plane_of >= 0
        if not band.any():
            continue
        a = np.asarray(e.start, dtype=np.float64)
        t = (np.asarray(e.end, dtype=np.float64) - a) / e.length_m
        outward = np.array([t[1], -t[0]])
        q = ev.plane_of[band]
        normals = np.array([ev.planes[int(k)][0] for k in q])
        slope = np.degrees(np.arccos(np.clip(np.abs(normals[:, 2]), 0.0, 1.0)))
        horiz = np.hypot(normals[:, 0], normals[:, 1])
        c = np.where(horiz > 0, (normals[:, :2] @ outward) / np.where(horiz > 0, horiz, 1.0), 0.0)
        drains = (slope < shell.FLAT_DEG) | (c >= cos45)
        s_along = along[band]
        height = _at(ev.planes, q, a + np.outer(s_along, t)) - ev.ground
        steps = max(1, round(e.length_m / RUN_STEP_M))
        width = e.length_m / steps
        which = np.minimum((s_along / width).astype(np.int64), steps - 1)
        for k in range(steps):
            here = which == k
            mine = here & drains
            if int(mine.sum()) >= RUN_MIN_POINTS and 2 * int(mine.sum()) > int(here.sum()):
                out.append((float(np.median(height[mine])), width))
    return out


def _strip(
    pts: NDArray[np.float64], edges: Sequence[shell.Edge], percentile: float, ground: float
) -> float | None:
    """A low percentile of the returns within :data:`STRIP_M` inside a side's edges, above the
    ground; ``None`` under :data:`MIN_POINTS` of them."""
    if not edges or pts.shape[0] == 0:
        return None
    keep = np.zeros(pts.shape[0], dtype=bool)
    for e in edges:
        keep |= _band(pts[:, :2], e, STRIP_M)[0]
    if int(keep.sum()) < MIN_POINTS:
        return None
    return float(np.percentile(pts[keep, 2], percentile)) - ground


def _plane_edge(ev: Evidence, edges: Sequence[shell.Edge]) -> float | None:
    """The plane holding most of the planed points along a side, where it meets the side's
    edges: its elevation at each of its points' feet on their edge, the median."""
    planes_seen: list[NDArray[np.int64]] = []
    heights: list[NDArray[np.float64]] = []
    for e in edges:
        band, along = _band(ev.pts[:, :2], e, shell.EDGE_BAND_M)
        band &= ev.plane_of >= 0
        if not band.any():
            continue
        a = np.asarray(e.start, dtype=np.float64)
        t = (np.asarray(e.end, dtype=np.float64) - a) / e.length_m
        foot = a + np.outer(along[band], t)
        q = ev.plane_of[band]
        planes_seen.append(q)
        heights.append(_at(ev.planes, q, foot))
    if not planes_seen:
        return None
    q_all = np.concatenate(planes_seen)
    if q_all.size < MIN_POINTS:
        return None
    main = int(np.bincount(q_all).argmax())
    return float(np.median(np.concatenate(heights)[q_all == main])) - ev.ground


def _rake_foot(ev: Evidence, edges: Sequence[shell.Edge]) -> float | None:
    """A gable end's height: where each rake's planes come down to at the rake's lower end
    (the corner's eave), the median by the rakes' length."""
    feet: list[tuple[float, float]] = []
    for e in edges:
        if e.kind != "rake":
            continue
        band, _ = _band(ev.pts[:, :2], e, shell.EDGE_BAND_M)
        band &= ev.plane_of >= 0
        if int(band.sum()) < MIN_POINTS:
            continue
        q = ev.plane_of[band]
        ends = [np.tile(np.asarray(p, dtype=np.float64), (q.size, 1)) for p in (e.start, e.end)]
        lower = np.minimum(_at(ev.planes, q, ends[0]), _at(ev.planes, q, ends[1]))
        feet.append((float(np.median(lower)) - ev.ground, e.length_m))
    return shell._weighted_median(feet) if feet else None


def used(own: float | None, building: float, gap_m: float) -> float:
    """The eave a setup uses for a side: the side's own when it has one at least ``gap_m``
    from the building's, else the building's."""
    if own is None or abs(own - building) < gap_m:
        return building
    return own


def side_heights(
    own: Mapping[str, float | None], building: float, grade_m: float | None
) -> dict[str, float]:
    """One side's wall height under every setup: the eave the setup uses, above that side's
    ground by section 153's rule."""
    out = {BUILDING: fc.side_height_m(building, grade_m)}
    for name in OWN:
        out[name] = fc.side_height_m(used(own.get(name), building, GAPS_M[0]), grade_m)
        out[name + OTHER_LEVEL] = fc.side_height_m(
            used(own.get(name), building, GAPS_M[1]), grade_m
        )
    return out


# ------------------------------------------------------------------ one house


def read_house(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
) -> dict[str, Any]:
    """One house as the product drafts it, and each side's eave under every candidate.
    ``code`` says why there is nothing to compare (no shell, no main eave, no walls)."""
    box = lc.mercator_box(box_lonlat)
    how = {"shift_m": shift, **dsc.product_how(settings, settings.geo_lidar_outline)}
    seen = shell.Seen()
    started = time.perf_counter()
    kept = shell.derive_kept(
        points,
        pin[0],
        pin[1],
        box,
        structure,
        when=settings.geo_shell_keep,
        by=settings.geo_shell_keep_by,
        seen=seen,
        **how,
    )
    derive_s = time.perf_counter() - started
    s = kept.shell
    out: dict[str, Any] = {"code": s.code, "seconds": {"derive": derive_s}}
    if s.eave_main_m is None or len(s.wall_outline_m) < 3 or s.ground_elevation_m is None:
        out["refused"] = True
        return out
    named = fc.sides(list(s.wall_outline_m))
    sides = [(name, az) for name, az, _, _ in named]
    grades = {g.side: g.grade_m for g in shell.side_grades(points, pin[0], pin[1], s, sides)}
    started = time.perf_counter()
    ev = evidence(points, box, s, seen, kept.how)
    assert ev is not None
    values = side_values(ev, sides)
    out["seconds"]["sides"] = time.perf_counter() - started
    eaves = [(float(e.height_m), e.length_m) for e in s.edges if e.kind == "eave" and e.height_m]
    out.update(
        {
            "eave_main_m": s.eave_main_m,
            "ground_m": s.ground_elevation_m,
            "building_points": s.building_points,
            "outline": s.outline_method,
            "levels": [[round(h, 3), round(w, 2)] for h, w in levels(eaves)],
            "sides": [
                {
                    "side": name,
                    "azimuth_deg": az,
                    "width_m": width,
                    "grade_m": grades.get(name),
                    "edges": [
                        {
                            "kind": e.kind,
                            "length_m": round(e.length_m, 2),
                            "height_m": None if e.height_m is None else round(e.height_m, 3),
                        }
                        for e in s.edges
                        if side_of(e, sides) == name
                    ],
                    "levels": [
                        [round(h, 3), round(w, 2)]
                        for h, w in levels(
                            [
                                (float(e.height_m), e.length_m)
                                for e in s.edges
                                if side_of(e, sides) == name and e.kind == "eave" and e.height_m
                            ]
                        )
                    ],
                    "run_levels": [
                        [round(h, 3), round(w, 2)]
                        for h, w in levels(
                            runs(ev, [e for e in s.edges if side_of(e, sides) == name])
                        )
                    ],
                    "own": values[name],
                }
                for name, az, width, _ in named
            ],
        }
    )
    return out


def habs_house(house_id: str, points_dir: Path, settings: Settings) -> dict[str, Any] | None:
    """A measured house from its stored points, at its truth's pin, with the footprint on
    record where its layer was kept (as :func:`evals.squared_outline_rerun.habs` reads it)."""
    known = {h.id: h for h in mt.load_all()}
    sub = points_dir / house_id
    if house_id not in known or not (sub / "points.npz").is_file():
        return None
    h = known[house_id]
    pin = (h.location.lon, h.location.lat)
    structure = None
    if (sub / "structures.json").is_file():
        found = structures.pick(_read(sub / "structures.json").get("features") or [], pin)
        structure = None if found is None else structures.as_record(found)
    meta = _read(sub / "points.json")
    return read_house(
        measure_points.load_points(sub),
        pin,
        meta["box_lonlat"],
        datum.lidar_shift_m(pin[1], pin[0]),
        structure,
        settings,
    )


def coverage_house(h: dsc.House, settings: Settings) -> dict[str, Any] | None:
    """A coverage-run house from the points its gather read."""
    box = h.lidar.get("box_lonlat")
    if h.points is None or not box:
        return None
    return read_house(
        measure_points.load_points(h.points), h.pin, box, h.shift, h.structure, settings
    )


# ------------------------------------------------------------------ the truth walls


@dataclass(frozen=True, slots=True)
class Wall:
    id: str
    house: str
    side: str | None  # None: the side the picture faces (``facing_deg``)
    part: str  # main | lower | gable
    truth_m: float
    how: str
    facing_deg: float | None = None


def drawn_walls(facades: Path = ft.FIXTURES, more: Path = WALLS) -> list[Wall]:
    """The transcribed facades (each a main wall, grade to eave) and this section's walls."""
    out = [
        Wall(f.id, f.house, f.side, "main", f.eave.ft / M_FT, f"drawn ({f.eave.how})")
        for f in ft.load_all(facades)
    ]
    for w in _read(more)["walls"]:
        if w["part"] not in PARTS:
            raise ValueError(f"{w['id']}: part {w['part']!r}")
        out.append(
            Wall(
                w["id"], w["house"], w["side"], w["part"], w["eave_ft"] / M_FT,
                f"drawn ({w['how']})",
            )
        )  # fmt: skip
    return out


def street_walls(run: Path = STREET_RUN) -> list[Wall]:
    """Section 145's walls that have a street height from a method using no lidar ground, less
    the one whose outline is not the home the picture shows. Which side and which part is
    known once the house is read (:func:`wall_row`)."""
    if not (run / "scores.json").is_file():
        return []
    scores = {r["house"]: r for r in _read(run / "scores.json")}
    out = []
    for folder in sorted(p for p in run.iterdir() if (p / "case.json").is_file()):
        case = _read(folder / "case.json")
        name = case["house"]
        methods = (scores.get(name) or {}).get("methods") or {}
        how = next((m for m in wg.STREET_METHODS if methods.get(m) is not None), None)
        if how is None or "seen" not in case or name in wg.NOT_THE_HOME_SEEN:
            continue
        out.append(
            Wall(
                f"{name}-street", name, None, "main", float(methods[how]), f"street ({how})",
                float(case["seen"]["facing_deg"]),
            )
        )  # fmt: skip
    return out


def street_part(drawn: Sequence[Wall], house: str, side: str) -> str:
    """The part of a street-measured wall: what the drawings say of that house's side where
    every drawn wall on it is the same part, else a main wall (section 153 scored the walls
    with no drawing as main walls, and they came within 3 % at the side's own ground)."""
    parts = {w.part for w in drawn if w.house == house and w.side == side}
    return parts.pop() if len(parts) == 1 else "main"


def truth_walls(run: Path = STREET_RUN) -> list[Wall]:
    return [*drawn_walls(), *street_walls(run)]


def half(walls: Sequence[Wall]) -> dict[str, str]:
    """Each house's half, by :data:`RULE`'s split: the houses with a drawn wall under a lower
    eave or a gable-end wall, and the others, each sorted by id and dealt in turn, the first to
    dev. Read from the truth files alone, so no house is derived to place it."""
    special = {w.house for w in walls if w.part != "main"}
    out: dict[str, str] = {}
    for group in (sorted(special), sorted({w.house for w in walls} - special)):
        for k, house in enumerate(group):
            out[house] = HALVES[k % 2]
    return out


def wall_row(
    wall: Wall, house: Mapping[str, Any], drawn: Sequence[Wall] = ()
) -> dict[str, Any] | None:
    """One truth wall scored on a read house: its side's height under every setup against the
    measured height. ``None`` when the house has no such side. ``drawn``: the drawn walls, for
    a street wall's part."""
    if house.get("refused"):
        return None
    sides = [(s["side"], float(s["azimuth_deg"]), float(s["width_m"]), 0) for s in house["sides"]]
    name = wall.side
    part = wall.part
    if name is None and wall.facing_deg is not None:
        near = wg.nearest_side(sides, wall.facing_deg)
        name = None if near is None else near[0]
        part = "main" if name is None else street_part(drawn, wall.house, name)
    side = next((s for s in house["sides"] if s["side"] == name), None)
    if side is None:
        return None
    building = float(house["eave_main_m"])
    heights = side_heights(side["own"], building, side["grade_m"])
    choices = [building, *(h for h, _ in side["levels"]), *(h for h, _ in side["run_levels"])]
    nearest = min(choices, key=lambda h: abs(fc.side_height_m(h, side["grade_m"]) - wall.truth_m))
    return {
        "wall": wall.id,
        "house": wall.house,
        "side": name,
        "part": part,
        "truth_m": wall.truth_m,
        "truth_how": wall.how,
        "grade_m": side["grade_m"],
        "levels": side["levels"],
        "run_levels": side["run_levels"],
        "own": side["own"],
        "refused": [c for c in OWN if side["own"].get(c) is None],
        "heights_m": heights,
        "pct": {k: wg.pct(v, wall.truth_m) for k, v in heights.items()},
        # Not a candidate: the best an engineer choosing among the side's levels could do.
        "nearest_level_pct": wg.pct(fc.side_height_m(nearest, side["grade_m"]), wall.truth_m),
    }


def table(rows: Sequence[Mapping[str, Any]], parts: Sequence[str] = PARTS) -> list[dict[str, Any]]:
    """Each setup's error over the rows of ``parts``."""
    rows = [r for r in rows if r["part"] in parts]
    out = []
    for name in setups():
        got = [float(r["pct"][name]) for r in rows]
        if not got:
            continue
        out.append(
            {
                "setup": name,
                "n": len(got),
                "mean_abs_pct": statistics.fmean(abs(v) for v in got),
                "mean_pct": statistics.fmean(got),
                "worst_pct": max(got, key=abs),
                "within_5": sum(1 for v in got if abs(v) <= 5.0),
                "within_10": sum(1 for v in got if abs(v) <= 10.0),
            }
        )
    return out


def tables(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "all": table(rows),
        "main": table(rows, ("main",)),
        "lower": table(rows, ("lower",)),
        "gable": table(rows, ("gable",)),
    }


# ------------------------------------------------------------------ the population


def population_summary(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Over the drafted houses: per candidate, the sides read and refused, how far the side's
    own eave is from the building's, and the same on the one-level houses alone."""
    drafted = {k: h for k, h in houses.items() if not h.get("refused")}
    one_level = {k for k, h in drafted.items() if len(h["levels"]) == 1}
    out: dict[str, Any] = {
        "houses": len(houses),
        "drafted": len(drafted),
        "refused": len(houses) - len(drafted),
        "one_level_houses": len(one_level),
        "sides": sum(len(h["sides"]) for h in drafted.values()),
        "candidates": {},
    }
    for name in OWN:
        apart: list[tuple[str, float]] = []
        refused = 0
        for k, h in drafted.items():
            for s in h["sides"]:
                own = s["own"].get(name)
                if own is None:
                    refused += 1
                else:
                    apart.append((k, float(own) - float(h["eave_main_m"])))
        level = [d for k, d in apart if k in one_level]
        sizes = sorted(abs(d) for _, d in apart)
        out["candidates"][name] = {
            "read": len(apart),
            "refused": refused,
            "median_apart_m": statistics.median(sizes) if sizes else None,
            "apart_half_m": sum(1 for v in sizes if v >= 0.5),
            "other_level": sum(1 for v in sizes if v >= shell.LEVEL_GAP_M),
            "lower": sum(1 for _, d in apart if d <= -shell.LEVEL_GAP_M),
            "higher": sum(1 for _, d in apart if d >= shell.LEVEL_GAP_M),
            "houses_with_other_level": len({k for k, d in apart if abs(d) >= shell.LEVEL_GAP_M}),
            "one_level_read": len(level),
            "one_level_same": sum(1 for d in level if abs(d) <= SAME_EAVE_M),
            # What the ``other level only`` rule would still change on a house of one eave.
            "one_level_other": sum(1 for d in level if abs(d) >= shell.LEVEL_GAP_M),
            "one_level_worst_m": max((abs(d) for d in level), default=None),
        }
    for key in ("derive", "sides"):
        secs = sorted(float(h["seconds"][key]) for h in drafted.values())
        out[f"seconds_{key}"] = (
            None
            if not secs
            else {
                "median": statistics.median(secs),
                "p95": secs[min(len(secs) - 1, int(0.95 * len(secs)))],
                "max": secs[-1],
            }
        )
    return out


# ------------------------------------------------------------------ the adopt rule


def adopt(
    dev: Sequence[Mapping[str, Any]],
    heldout: Sequence[Mapping[str, Any]],
    population: Mapping[str, Any],
) -> dict[str, Any]:
    """:data:`RULE`'s adopt tests for every setup but today's, and the first that passes all."""
    a = RULE["adopt"]

    def lower_ok(rows: Sequence[Mapping[str, Any]], name: str) -> bool | None:
        mine = [r for r in rows if r["part"] == "lower"]
        if not mine:
            return None
        return all(
            abs(r["pct"][name]) <= a["lower_pct"] and abs(r["pct"][name]) < abs(r["pct"][BUILDING])
            for r in mine
        )

    def main_ok(rows: Sequence[Mapping[str, Any]], name: str) -> bool | None:
        mine = [r for r in rows if r["part"] == "main"]
        if not mine:
            return None
        got = statistics.fmean(abs(r["pct"][name]) for r in mine)
        base = statistics.fmean(abs(r["pct"][BUILDING]) for r in mine)
        worst = max(abs(r["pct"][name]) - abs(r["pct"][BUILDING]) for r in mine)
        return bool(got <= base + a["main_mean_points"] and worst <= a["main_wall_points"])

    out: dict[str, Any] = {"setups": {}, "choice": None}
    for name in setups()[1:]:
        base = name.removesuffix(OTHER_LEVEL)
        p = population["candidates"][base]
        # A rule setup leaves a one-level side alone unless it reads another level there.
        same = p["one_level_same"] if name == base else p["one_level_read"] - p["one_level_other"]
        share = same / p["one_level_read"] if p["one_level_read"] else None
        tests = {
            "lower": lower_ok(heldout, name),
            "main": main_ok(heldout, name),
            "level_houses": None if share is None else share >= a["level_share"],
            "both_halves": lower_ok(dev, name) is not False and main_ok(dev, name) is not False,
        }
        passed = all(v is True for v in tests.values())
        out["setups"][name] = {**tests, "level_share": share, "passes": passed}
        if passed and out["choice"] is None:
            out["choice"] = name
    return out


# ------------------------------------------------------------------ the report


def _f(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value:+.{digits}f}"


def _m(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _table_md(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [
        "| Setup | Walls | Mean abs % | Mean % | Worst % | Within 5 % | Within 10 % |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for t in rows:
        lines.append(
            f"| {t['setup']} | {t['n']} | {t['mean_abs_pct']:.1f} | {_f(t['mean_pct'])} | "
            f"{_f(t['worst_pct'])} | {t['within_5']} | {t['within_10']} |"
        )
    return lines


def walls_markdown(doc: Mapping[str, Any]) -> str:
    lines = [f"# Side eaves: the {doc['half']} walls", ""]
    lines += [
        "| Wall | Part | Truth m | How | Side's eave runs m (length) | Building % | "
        + " | ".join(f"{c} %" for c in OWN)
        + " | Nearest level % |",
        "|---|---|---:|---|---|---:|" + "---:|" * (len(OWN) + 1),
    ]
    for r in doc["rows"]:
        lv = ", ".join(f"{h:.2f} ({w:.1f})" for h, w in r["run_levels"]) or "none"
        lines.append(
            f"| {r['wall']} ({r['side']}) | {r['part']} | {r['truth_m']:.2f} | {r['truth_how']} "
            f"| {lv} | {_f(r['pct'][BUILDING])} | "
            + " | ".join(("refused" if c in r["refused"] else _f(r["pct"][c])) for c in OWN)
            + f" | {_f(r['nearest_level_pct'])} |"
        )
    for key, title in (("all", "Every wall"), ("main", "Main walls"), ("lower", "Walls under a "
                       "lower eave"), ("gable", "Gable-end walls")):  # fmt: skip
        if doc["tables"][key]:
            lines += ["", f"## {title}", "", *_table_md(doc["tables"][key])]
    return "\n".join(lines) + "\n"


def population_markdown(doc: Mapping[str, Any]) -> str:
    s = doc["summary"]
    lines = [
        "# Side eaves: the coverage houses",
        "",
        f"{s['houses']} houses with stored points, {s['drafted']} drafted, {s['sides']} sides; "
        f"{s['one_level_houses']} houses have one eave level.",
        "",
        "| Candidate | Sides read | Refused | Median apart m | 0.5 m or more | Another level "
        "(lower / higher) | Houses with one | One-level sides same / read | Worst m |",
        "|---|---:|---:|---:|---:|---|---:|---|---:|",
    ]
    for name, c in s["candidates"].items():
        lines.append(
            f"| {name} | {c['read']} | {c['refused']} | "
            f"{_m(c['median_apart_m'])} | "
            f"{c['apart_half_m']} | {c['other_level']} ({c['lower']} / {c['higher']}) | "
            f"{c['houses_with_other_level']} | {c['one_level_same']} / {c['one_level_read']} | "
            f"{_m(c['one_level_worst_m'])} |"
        )
    for key in ("derive", "sides"):
        t = s[f"seconds_{key}"]
        if t:
            lines += [
                "",
                f"Seconds a house, {key}: median {t['median']:.2f}, 95th percentile "
                f"{t['p95']:.2f}, most {t['max']:.2f}.",
            ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the stages


def _houses_for(
    walls: Sequence[Wall], points_dir: Path, settings: Settings
) -> dict[str, dict[str, Any]]:
    coverage = dsc.load_houses() if dsc.GATHERS.is_dir() else {}
    out: dict[str, dict[str, Any]] = {}
    for name in sorted({w.house for w in walls}):
        got = habs_house(name, points_dir, settings)
        if got is None and name in coverage:
            got = coverage_house(coverage[name], settings)
        if got is not None:
            out[name] = got
    return out


def scored_walls(
    walls: Sequence[Wall], houses: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    rows = []
    for w in walls:
        if w.house in houses:
            row = wall_row(w, houses[w.house], [d for d in walls if d.side is not None])
            if row is not None:
                rows.append(row)
    return rows


def run_walls(args: argparse.Namespace) -> int:
    frozen = args.root / "frozen.json"
    if args.half == "heldout" and (
        not frozen.is_file() or _read(frozen)["rule_sha256"] != rule_hash()
    ):
        print("refused: the held-out half is read only after `freeze` on this rule")
        return 2
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    rec.dataset(WALLS, name="side_eaves/walls_v1")
    for path in sorted(ft.FIXTURES.glob("*.json")):
        rec.dataset(path, name=f"measure_facades/{path.stem}")
    if (args.street / "scores.json").is_file():
        rec.input("street_scores", args.street / "scores.json")
    halves = half(truth_walls(args.street))
    walls = [w for w in truth_walls(args.street) if halves[w.house] == args.half]
    mine = _houses_for(walls, args.points, settings)
    rows = scored_walls(walls, mine)
    for r in rows:
        rec.case(r["wall"], "passed", detail={"part": r["part"], "pct": r["pct"]})
    doc = {
        "half": args.half,
        "rule_sha256": rule_hash(),
        "halves": halves,
        "rows": rows,
        "tables": tables(rows),
        "houses": mine,
        "outline": settings.geo_lidar_outline,
    }
    _write(args.out / "walls.json", doc)
    (args.out / "walls.md").write_text(walls_markdown(doc), encoding="utf-8")
    print(f"{args.half}: {len(rows)} walls on {len(mine)} houses: {args.out / 'walls.md'}")
    rec.finish({"half": args.half, "walls": len(rows), "houses": len(mine)})
    return 0


def run_population(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    houses: dict[str, dict[str, Any]] = {}
    for name, h in sorted(dsc.load_houses().items()):
        if args.limit is not None and len(houses) >= args.limit:
            break
        got = coverage_house(h, settings)
        if got is None:
            continue
        houses[name] = got
        rec.case(name, "passed", detail={"code": got["code"], "levels": got.get("levels")})
    summary = population_summary(houses)
    doc = {"rule_sha256": rule_hash(), "summary": summary, "houses": houses}
    _write(args.out / "population.json", doc)
    (args.out / "population.md").write_text(population_markdown(doc), encoding="utf-8")
    print(f"{summary['drafted']} of {summary['houses']} drafted: {args.out / 'population.md'}")
    rec.finish({"houses": summary["houses"], "drafted": summary["drafted"]})
    return 0


def run_freeze(args: argparse.Namespace) -> int:
    """Write the rule, its hash and the commit; refuses a dirty tree or an existing freeze."""
    path = args.root / "frozen.json"
    if path.is_file():
        print("refused: already frozen")
        return 2
    here = Path(__file__).resolve().parent
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "."], cwd=here, capture_output=True, text=True
    ).stdout.strip()
    if dirty:
        print("refused: commit the harness before freezing")
        return 2
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True
    ).stdout.strip()
    _write(
        path,
        {
            "rule": RULE,
            "rule_sha256": rule_hash(),
            "walls_sha256": hashlib.sha256(WALLS.read_bytes()).hexdigest(),
            "commit": sha,
            "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "note": args.note,
        },
    )
    print("frozen", rule_hash()[:16], sha[:8])
    return 0


def run_report(args: argparse.Namespace) -> int:
    dev = _read(args.dev / "walls.json")
    held = _read(args.heldout / "walls.json")
    pop = _read(args.population / "population.json")
    both = [*dev["rows"], *held["rows"]]
    doc = {
        "frozen": _read(args.root / "frozen.json"),
        "tables": {"dev": dev["tables"], "heldout": held["tables"], "both": tables(both)},
        "adopt": adopt(dev["rows"], held["rows"], pop["summary"]),
        "population": pop["summary"],
    }
    _write(args.out / "report.json", doc)
    print(json.dumps(doc["adopt"], indent=1))
    return 0


def _steady(value: Any) -> Any:
    """A run's record without what differs between two runs of the same code: the seconds."""
    if isinstance(value, dict):
        return {k: _steady(v) for k, v in value.items() if k != "seconds"}
    if isinstance(value, list):
        return [_steady(v) for v in value]
    return value


def same_run(a: Any, b: Any) -> bool:
    """Two runs' records agree in everything but the seconds (the summary's timings too)."""

    def strip(doc: Any) -> Any:
        doc = _steady(doc)
        if isinstance(doc, dict) and isinstance(doc.get("summary"), dict):
            doc["summary"] = {
                k: v for k, v in doc["summary"].items() if not k.startswith("seconds_")
            }
        return doc

    return bool(strip(a) == strip(b))


def run_compare(args: argparse.Namespace) -> int:
    ok = True
    for name in ("walls.json", "population.json"):
        one, two = args.out / name, args.other / name
        if one.is_file() and two.is_file():
            same = same_run(_read(one), _read(two))
            print(name, "same" if same else "DIFFERENT")
            ok &= same
    return 0 if ok else 1


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.side_eaves", description=__doc__)
    p.add_argument("stage", choices=("walls", "population", "freeze", "report", "compare"))
    p.add_argument("--root", type=Path, default=DATA / "verification" / COMPONENT / VERSION)
    p.add_argument("--out", type=Path, help="a new folder for the run's record")
    p.add_argument("--half", choices=HALVES)
    p.add_argument("--points", type=Path, default=HABS_POINTS, help="stored HABS points")
    p.add_argument("--street", type=Path, default=STREET_RUN, help="a street_measure run")
    p.add_argument("--limit", type=int, help="the first houses of the coverage run only")
    p.add_argument("--note", default="", help="what was seen before the freeze (freeze)")
    p.add_argument("--dev", type=Path)
    p.add_argument("--heldout", type=Path)
    p.add_argument("--population", type=Path)
    p.add_argument("--other", type=Path, help="the run to compare with (compare)")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "freeze":
        return run_freeze(args)
    if args.out is None:
        raise SystemExit("--out is required")
    if args.stage == "walls":
        if args.half is None:
            raise SystemExit("--half is required")
        return run_walls(args)
    if args.stage == "population":
        return run_population(args)
    if args.stage == "report":
        return run_report(args)
    return run_compare(args)


if __name__ == "__main__":
    raise SystemExit(main())
