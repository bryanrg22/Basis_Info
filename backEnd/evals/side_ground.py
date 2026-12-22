"""``python -m evals.side_ground``: does each side's own ground (EVAL_REPORT 153) still work
under the squared roof outline, and what would make it steadier? (EVAL_REPORT 200). A
measurement; nothing here is in the product.

**The question.** Section 153 gave a side of the building its own wall height where the ground
beside it is 0.5 m or more from the building's one ground (``GEO_SHELL_SIDE_GRADES``,
:func:`basis.geo.shell.side_grades`, :func:`basis.geo.facade.side_height_m`). It was chosen
under the grid roof outline. Section 194 made the squared outline the default, and section 199
saw one of the two sloped walls section 153 fixed read short again: its side's ground now reads
0.46 m from the building's, just under the line. This harness reads every house under both
outlines from the same stored points and scores the rule and its alternatives.

**The readings** (:data:`READINGS`; :func:`side_grounds`): how a side's ground is read.

* ``strip``: today's, the median of the ground returns 0.5 to 2 m outside the roof outline in
  front of the side (:func:`basis.geo.shell.side_grades`); ``strip 3 m`` and ``strip 5 m`` the
  same out to 3 and 5 m.
* ``box strip``: the same 0.5 to 2 m, measured from the outline's bounding rectangle along its
  main axis (the four lines the sides are named for), so a step or a notch in the outline does
  not move the strip.
* ``plane``: one plane through the ground returns 0.5 to 5 m outside the outline, read at the
  middle of the side 1.25 m out (the lot's slope; a bump beside one wall does not move it).

**The rules** (:data:`RULES`; :func:`rule_height`): what a side's height is, given the
building's height and the side's ground less the building's.

* ``building``: the building's one height (before section 153).
* ``line 0.5 m`` (today) and other lines: the side's own where its ground is that far away.
* ``always``: every side its own.
* ``ramp``: nothing below the first figure, the side's own above the second, and in between a
  share of the difference, so a centimetre of ground never moves a wall by half a metre.
* ``across``: today's line, or 0.25 m where the opposite side's ground lies the other way and
  the two are 0.75 m apart (a lot that slopes through the building, not a bump at one wall).

**The truth** is section 199's main walls (:func:`evals.side_eaves.truth_walls`; a wall under a
lower eave or a gable end is wrong for its eave, whatever its ground, and is left out). Houses
fall in a development or a held-out half by :func:`half`; the held-out half is read only after
``freeze`` has written :data:`RULE` and the commit.

**Stages.** ``walls --half dev|heldout``; ``population`` (every stored house of the coverage
run under both outlines: how far a side's ground moves between them, how many sides each setup
changes, the seconds a house); ``freeze``; ``report``; ``compare``. Reads stored points only:
no network, no paid call.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.config import Settings
from basis.geo import datum, lidar, shell, structures
from basis.geo import facade as fc
from basis.geo.geometry import to_mercator
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import measure_truth as mt
from evals import side_eaves as se
from evals import wall_grades as wg

COMPONENT: Final = "side_ground"
VERSION: Final = "v1"
DATA: Final = se.DATA
OUTLINES: Final[tuple[lidar.OutlineMethod, ...]] = ("grid", "squared")
TODAY_OUTLINE: Final = "squared"
HALVES: Final = ("dev", "heldout")
#: The walls section 153 measured on a sloping lot. Both were printed by sections 153 and 199.
SLOPED: Final = ("h001", "h002")

# The readings.
STRIP: Final = "strip"
STRIP_3: Final = "strip 3 m"
STRIP_5: Final = "strip 5 m"
BOX: Final = "box strip"
PLANE: Final = "plane"
READINGS: Final = (STRIP, STRIP_3, STRIP_5, BOX, PLANE)
PLANE_RING_M: Final = (0.5, 5.0)
PLANE_OUT_M: Final = 1.25  # the middle of today's strip
PLANE_MIN_POINTS: Final = 30
PLANE_TRIM: Final = 2.5  # residuals over this many robust sigmas are left out of the refit

# The rules.
BUILDING: Final = "building"
ALWAYS: Final = "always"
LINES_M: Final = (0.2, 0.25, 0.3, 0.4, 0.5, 0.6)
RAMPS_M: Final = ((0.25, 0.5), (0.3, 0.6))
ACROSS: Final = "across"
ACROSS_NEAR_M: Final = 0.25
ACROSS_APART_M: Final = 0.75
TODAY: Final = (STRIP, "line 0.5 m")
# The setup the frozen rule picked (200.6), built as ``GEO_SHELL_SIDE_GRADE_RULE=ramp``, off.
PICKED: Final = (STRIP_3, "ramp 0.25 to 0.5 m")


def line(at_m: float) -> str:
    return f"line {at_m:g} m"


def ramp(low_m: float, high_m: float) -> str:
    return f"ramp {low_m:g} to {high_m:g} m"


RULES: Final = (
    BUILDING,
    *(line(v) for v in LINES_M),
    ALWAYS,
    *(ramp(a, b) for a, b in RAMPS_M),
    ACROSS,
)

#: A side's height differing by more than this between the two outlines is counted as moved.
MOVED_PCT: Final = 5.0
#: A house whose every side reads under this from the building's ground, under both outlines.
LEVEL_M: Final = 0.25
LEVEL_MOVE_M: Final = 0.15

RULE: Final[dict[str, Any]] = {
    "section": "EVAL_REPORT 200",
    "split": (
        "by house, from the truth files alone: the two houses with a wall measured on a "
        "sloping lot (h001, h002) sorted by id and dealt in turn, the first to dev; then "
        "the other houses with a main wall, the same way"
    ),
    "scored": "main walls only, under the squared outline (today's default)",
    "readings": list(READINGS),
    "rules": list(RULES),
    "adopt": {
        "what": (
            "a setup (a reading and a rule) other than today's is worth building, behind a "
            "setting that ships off, only if every line below holds; among those that do, "
            "the one nearest today's (today's reading first, then the highest line)"
        ),
        "sloped_within_pct": 5.0,
        "sloped": "both sloped walls (h001 dev, h002 held out) within this of their truth",
        "margin": (
            "for a rule with one line: each sloped wall's side reads beyond the line, and "
            "each other wall's side short of it, by at least the 90th percentile of how far "
            "the grid and the squared outline read one side apart under that reading (the "
            "population); a line a known wall clears by less is the same knife-edge again"
        ),
        "level_worst_points": 3.0,
        "level": (
            "no other wall, in either half, more than this many points worse than under "
            "today's rule; and on the held-out half's other walls a mean absolute error no "
            "more than 1 point over today's rule's"
        ),
        "heldout_level_worse_points": 1.0,
        "steadier": (
            "population: fewer sides whose height differs by more than 5 % between the grid "
            "and the squared outline than under today's rule"
        ),
        "level_houses_moved_pct": 1.0,
        "level_houses": (
            "population: on houses whose every side reads under 0.25 m from the building's "
            "ground by today's reading under both outlines, at most this share of sides "
            "moves more than 0.15 m from the building's height"
        ),
        "seconds_per_house": 0.05,
    },
    "seen_before_the_freeze": (
        "h001's side ground under both outlines (section 199 printed 0.46 and 0.63 m) and "
        "h002's under the grid (section 153: 1.18 m); the development half in full, which "
        "is what the readings, the rules and these adopt lines were written after. Every "
        "wall's grid reading is in section 153's table. So no sloped wall is blind; the "
        "held-out half is blind for its squared readings and for every reading but today's"
    ),
}


def rule_hash() -> str:
    return hashlib.sha256(json.dumps(RULE, sort_keys=True).encode()).hexdigest()


def setups() -> list[tuple[str, str]]:
    return [(r, k) for r in READINGS for k in RULES if not (k == BUILDING and r != STRIP)]


def label(setup: tuple[str, str]) -> str:
    return BUILDING if setup[1] == BUILDING else f"{setup[0]}, {setup[1]}"


_write = se._write
_read = se._read


# ------------------------------------------------------------------ the rules


def rule_height(
    rule: str, eave_m: float, grade_m: float | None, opposite_m: float | None = None
) -> float:
    """One side's wall height under ``rule``: ``eave_m`` the building's one height,
    ``grade_m`` the side's ground less the building's (``None``: no ground read there),
    ``opposite_m`` the same for the side across the building."""
    if grade_m is None or rule == BUILDING:
        return eave_m
    size = abs(grade_m)
    if rule == ALWAYS:
        return eave_m - grade_m
    if rule == line(fc.SIDE_GRADE_MIN_M):
        return fc.side_height_m(eave_m, grade_m)  # the product's own
    for at in LINES_M:
        if rule == line(at):
            return eave_m if size < at else eave_m - grade_m
    if rule == ramp(*fc.SIDE_GRADE_RAMP_M):
        return fc.side_height_m(eave_m, grade_m, "ramp")  # the product's own, off by default
    for low, high in RAMPS_M:
        if rule == ramp(low, high):
            share = min(1.0, max(0.0, (size - low) / (high - low)))
            return eave_m - share * grade_m
    if rule == ACROSS:
        if size >= fc.SIDE_GRADE_MIN_M:
            return eave_m - grade_m
        through = (
            opposite_m is not None
            and size >= ACROSS_NEAR_M
            and (grade_m > 0) != (opposite_m > 0)
            and abs(grade_m - opposite_m) >= ACROSS_APART_M
        )
        return eave_m - grade_m if through else eave_m
    raise ValueError(f"unknown rule {rule!r}")


# ------------------------------------------------------------------ the readings


def _ground_outside(
    points: shell.ShellPoints, lon: float, lat: float, s: shell.Shell, far_m: float
) -> tuple[NDArray[np.float64], NDArray[np.float64], NDArray[np.float64]]:
    """The ground returns within ``far_m`` of the roof outline's bounds, in the shell's frame
    (metres east and north of the pin; :func:`basis.geo.shell.side_grades`'s own)."""
    ring = np.asarray(s.roof_outline_m, dtype=np.float64)
    k = math.cos(math.radians(lat))
    cx, cy = to_mercator(lon, lat)
    px, py = cx - s.datum_shift_m[0] / k, cy - s.datum_shift_m[1] / k
    is_ground = points.cls == lidar.GROUND
    east = (points.x[is_ground] - px) * k
    north = (points.y[is_ground] - py) * k
    z = points.z[is_ground]
    box = (
        (east >= ring[:, 0].min() - far_m)
        & (east <= ring[:, 0].max() + far_m)
        & (north >= ring[:, 1].min() - far_m)
        & (north <= ring[:, 1].max() + far_m)
    )
    return east[box], north[box], z[box]


def _outside_distance(
    ring: NDArray[np.float64], east: NDArray[np.float64], north: NDArray[np.float64]
) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Each point's distance to the ring and whether it is outside it."""
    a, b = ring, np.roll(ring, -1, axis=0)
    ab = b - a
    length2 = np.maximum((ab**2).sum(axis=1), 1e-12)
    dist = np.empty(east.size)
    outside = np.empty(east.size, dtype=bool)
    for start in range(0, east.size, 4096):
        e, n = east[start : start + 4096], north[start : start + 4096]
        t = (e[:, None] - a[None, :, 0]) * ab[None, :, 0] + (n[:, None] - a[None, :, 1]) * ab[
            None, :, 1
        ]
        t = np.clip(t / length2[None, :], 0.0, 1.0)
        dx = e[:, None] - (a[None, :, 0] + t * ab[None, :, 0])
        dy = n[:, None] - (a[None, :, 1] + t * ab[None, :, 1])
        dist[start : start + 4096] = np.hypot(dx, dy).min(axis=1)
        rise = b[None, :, 1] - a[None, :, 1]
        crosses = ((a[None, :, 1] > n[:, None]) != (b[None, :, 1] > n[:, None])) & (
            e[:, None]
            < ab[None, :, 0] * (n[:, None] - a[None, :, 1]) / np.where(rise == 0, 1e-12, rise)
            + a[None, :, 0]
        )
        outside[start : start + 4096] = crosses.sum(axis=1) % 2 == 0
    return dist, outside


def _unit(azimuth_deg: float) -> tuple[float, float]:
    """A compass bearing as (east, north)."""
    r = math.radians(azimuth_deg)
    return math.sin(r), math.cos(r)


def box_grades(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    s: shell.Shell,
    sides: Sequence[tuple[str, float]],
    *,
    strip_m: tuple[float, float] = shell.SIDE_GRADE_STRIP_M,
) -> dict[str, tuple[float | None, int]]:
    """Each side's ground less the building's, read in a strip ``strip_m`` beyond the roof
    outline's farthest reach along that side's bearing and no wider than the outline across
    it: the bounding rectangle's side, so the outline's steps do not shape the strip."""
    ring = np.asarray(s.roof_outline_m, dtype=np.float64)
    ground = s.ground_elevation_m
    if ring.shape[0] < 3 or ground is None:
        return {name: (None, 0) for name, _ in sides}
    # Ground past the outline's farthest reach is outside the outline: no inside test needed.
    # A strip along a bearing the outline is not square to reaches past the outline's own
    # bounds by up to its size, so the ground is gathered that much wider.
    wide = strip_m[1] + float(np.ptp(ring, axis=0).max())
    east, north, z = _ground_outside(points, lon, lat, s, wide)
    out: dict[str, tuple[float | None, int]] = {}
    for name, azimuth in sides:
        ux, uy = _unit(azimuth)
        vx, vy = uy, -ux
        reach = float((ring[:, 0] * ux + ring[:, 1] * uy).max())
        across = ring[:, 0] * vx + ring[:, 1] * vy
        along = east * ux + north * uy - reach
        side = east * vx + north * vy
        mine = (
            (along >= strip_m[0])
            & (along <= strip_m[1])
            & (side >= across.min())
            & (side <= across.max())
        )
        count = int(mine.sum())
        ok = count >= shell.SIDE_GRADE_MIN_POINTS
        out[name] = (float(np.median(z[mine])) - ground if ok else None, count)
    return out


def plane_grades(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    s: shell.Shell,
    sides: Sequence[tuple[str, float]],
    *,
    ring_m: tuple[float, float] = PLANE_RING_M,
    out_m: float = PLANE_OUT_M,
) -> dict[str, tuple[float | None, int]]:
    """Each side's ground less the building's, from one plane through the ground returns
    ``ring_m`` outside the roof outline (least squares, refitted once without the returns
    more than :data:`PLANE_TRIM` robust sigmas off it), read ``out_m`` beyond the middle of
    the outline's reach along the side's bearing."""
    ring = np.asarray(s.roof_outline_m, dtype=np.float64)
    ground = s.ground_elevation_m
    none: dict[str, tuple[float | None, int]] = {name: (None, 0) for name, _ in sides}
    if ring.shape[0] < 3 or ground is None:
        return none
    east, north, z = _ground_outside(points, lon, lat, s, ring_m[1])
    dist, outside = _outside_distance(ring, east, north)
    keep = outside & (dist >= ring_m[0]) & (dist <= ring_m[1])
    east, north, z = east[keep], north[keep], z[keep]
    if z.size < PLANE_MIN_POINTS:
        return none
    design = np.column_stack([np.ones(z.size), east, north])
    coef, *_ = np.linalg.lstsq(design, z, rcond=None)
    resid = z - design @ coef
    sigma = 1.4826 * float(np.median(np.abs(resid - np.median(resid))))
    good = np.abs(resid) <= PLANE_TRIM * max(sigma, 0.02)
    if int(good.sum()) >= PLANE_MIN_POINTS:
        coef, *_ = np.linalg.lstsq(design[good], z[good], rcond=None)
    used = int(good.sum()) if int(good.sum()) >= PLANE_MIN_POINTS else int(z.size)
    out: dict[str, tuple[float | None, int]] = {}
    for name, azimuth in sides:
        ux, uy = _unit(azimuth)
        vx, vy = uy, -ux
        along = ring[:, 0] * ux + ring[:, 1] * uy
        across = ring[:, 0] * vx + ring[:, 1] * vy
        mid = 0.5 * (float(across.min()) + float(across.max()))
        at = float(along.max()) + out_m
        e, n = at * ux + mid * vx, at * uy + mid * vy
        out[name] = (float(coef[0] + coef[1] * e + coef[2] * n) - ground, used)
    return out


def side_grounds(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    s: shell.Shell,
    sides: Sequence[tuple[str, float]],
) -> dict[str, dict[str, tuple[float | None, int]]]:
    """Every reading's ground for each side: ``{reading: {side: (grade m, points)}}``."""

    def product(strip: tuple[float, float]) -> dict[str, tuple[float | None, int]]:
        got = shell.side_grades(points, lon, lat, s, sides, strip_m=strip)
        return {g.side: (g.grade_m, g.points) for g in got}

    return {
        STRIP: product(shell.SIDE_GRADE_STRIP_M),
        STRIP_3: product(shell.SIDE_GRADE_RAMP_STRIP_M),  # the product's, under ramp
        STRIP_5: product((shell.SIDE_GRADE_STRIP_M[0], 5.0)),
        BOX: box_grades(points, lon, lat, s, sides),
        PLANE: plane_grades(points, lon, lat, s, sides),
    }


def opposite(sides: Sequence[tuple[str, float]], name: str) -> str | None:
    """The side across the building from ``name`` (its bearing turned half round)."""
    mine = next((az for n, az in sides if n == name), None)
    if mine is None:
        return None
    best = min(
        (s for s in sides if s[0] != name),
        key=lambda s: abs((s[1] - mine) % 360.0 - 180.0),
        default=None,
    )
    if best is None or abs((best[1] - mine) % 360.0 - 180.0) > 45.0:
        return None
    return best[0]


# ------------------------------------------------------------------ one house


def read_outline(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    outline: lidar.OutlineMethod,
) -> dict[str, Any]:
    """One house under one roof outline, as the product drafts it, and each side's ground
    under every reading and its height under every setup."""
    box = lc.mercator_box(box_lonlat)
    how = {"shift_m": shift, **dsc.product_how(settings, outline)}
    kept = shell.derive_kept(
        points,
        pin[0],
        pin[1],
        box,
        structure,
        when=settings.geo_shell_keep,
        by=settings.geo_shell_keep_by,
        **how,
    )
    s = kept.shell
    out: dict[str, Any] = {"code": s.code, "outline": s.outline_method}
    if s.eave_main_m is None or len(s.wall_outline_m) < 3 or s.ground_elevation_m is None:
        out["refused"] = True
        return out
    named = fc.sides(list(s.wall_outline_m))
    sides = [(name, az) for name, az, _, _ in named]
    started = time.perf_counter()
    today = shell.side_grades(points, pin[0], pin[1], s, sides)
    seconds_today = time.perf_counter() - started
    started = time.perf_counter()
    grounds = side_grounds(points, pin[0], pin[1], s, sides)
    seconds_all = time.perf_counter() - started
    assert {g.side: g.grade_m for g in today} == {k: v[0] for k, v in grounds[STRIP].items()}
    eave = float(s.eave_main_m)
    rows = []
    for name, az, width, _ in named:
        across = opposite(sides, name)
        heights = {}
        for reading, rule in setups():
            grade = grounds[reading][name][0]
            other = None if across is None else grounds[reading][across][0]
            heights[label((reading, rule))] = rule_height(rule, eave, grade, other)
        rows.append(
            {
                "side": name,
                "azimuth_deg": az,
                "width_m": width,
                "opposite": across,
                "grade_m": {r: grounds[r][name][0] for r in READINGS},
                "points": {r: grounds[r][name][1] for r in READINGS},
                "heights_m": heights,
            }
        )
    out.update(
        {
            "eave_main_m": eave,
            "ground_m": float(s.ground_elevation_m),
            "roof_area_m2": s.roof_area_m2,
            "corners": len(s.roof_outline_m),
            "sides": rows,
            "seconds": {"today": seconds_today, "all_readings": seconds_all},
        }
    )
    return out


def read_house(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
) -> dict[str, Any]:
    """One house under both outlines, from the same points."""
    return {
        o: read_outline(points, pin, box_lonlat, shift, structure, settings, o) for o in OUTLINES
    }


def habs_house(house_id: str, points_dir: Path, settings: Settings) -> dict[str, Any] | None:
    """A measured house from its stored points (as :func:`evals.side_eaves.habs_house`)."""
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


def main_walls(run: Path = se.STREET_RUN) -> list[se.Wall]:
    """Section 199's walls less the drawn ones under a lower eave or at a gable end. A street
    wall's part is known once its side is (:func:`wall_row`)."""
    return [w for w in se.truth_walls(run) if w.part == "main"]


def half(walls: Sequence[se.Wall]) -> dict[str, str]:
    """Each house's half, by :data:`RULE`'s split, from the truth files alone."""
    houses = {w.house for w in walls}
    out: dict[str, str] = {}
    for group in (sorted(houses & set(SLOPED)), sorted(houses - set(SLOPED))):
        for k, house in enumerate(group):
            out[house] = HALVES[k % 2]
    return out


def wall_row(
    wall: se.Wall, house: Mapping[str, Any], drawn: Sequence[se.Wall] = ()
) -> dict[str, Any] | None:
    """One truth wall on a house read under both outlines: its side's ground under every
    reading and its height under every setup against the measured height, per outline.
    ``None``: an outline has no such side, or the wall stands under another eave (a street
    wall on a side the drawings give a lower eave)."""
    per: dict[str, Any] = {}
    for outline in OUTLINES:
        got = house.get(outline) or {}
        if got.get("refused") or "sides" not in got:
            return None
        sides = [(s["side"], float(s["azimuth_deg"]), float(s["width_m"]), 0) for s in got["sides"]]
        name = wall.side
        if name is None and wall.facing_deg is not None:
            near = wg.nearest_side(sides, wall.facing_deg)
            name = None if near is None else near[0]
            if name is not None and se.street_part(drawn, wall.house, name) != "main":
                return None
        side = next((s for s in got["sides"] if s["side"] == name), None)
        if side is None:
            return None
        per[outline] = {
            "side": name,
            "eave_main_m": got["eave_main_m"],
            "grade_m": side["grade_m"],
            "points": side["points"],
            "heights_m": side["heights_m"],
            "pct": {k: wg.pct(v, wall.truth_m) for k, v in side["heights_m"].items()},
        }
    return {
        "wall": wall.id,
        "house": wall.house,
        "sloped": wall.house in SLOPED,
        "truth_m": wall.truth_m,
        "truth_how": wall.how,
        **per,
    }


def scored_walls(
    walls: Sequence[se.Wall], houses: Mapping[str, Mapping[str, Any]], run: Path = se.STREET_RUN
) -> list[dict[str, Any]]:
    drawn = [w for w in se.truth_walls(run) if w.side is not None]
    rows = []
    for w in walls:
        if w.house in houses:
            row = wall_row(w, houses[w.house], drawn)
            if row is not None:
                rows.append(row)
    return rows


def table(rows: Sequence[Mapping[str, Any]], outline: str) -> list[dict[str, Any]]:
    """Each setup's error over ``rows`` under ``outline``."""
    out = []
    for setup in setups():
        name = label(setup)
        pcts = [(r["wall"], float(r[outline]["pct"][name])) for r in rows]
        if not pcts:
            continue
        worst = max(pcts, key=lambda p: abs(p[1]))
        out.append(
            {
                "setup": name,
                "reading": setup[0],
                "rule": setup[1],
                "walls": len(pcts),
                "mean_abs_pct": statistics.fmean(abs(p) for _, p in pcts),
                "mean_pct": statistics.fmean(p for _, p in pcts),
                "worst_pct": worst[1],
                "worst_wall": worst[0],
                "within_5": sum(abs(p) <= 5.0 for _, p in pcts),
                "within_10": sum(abs(p) <= 10.0 for _, p in pcts),
            }
        )
    return out


def tables(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    level = [r for r in rows if not r["sloped"]]
    sloped = [r for r in rows if r["sloped"]]
    return {
        o: {"all": table(rows, o), "level": table(level, o), "sloped": table(sloped, o)}
        for o in OUTLINES
    }


# ------------------------------------------------------------------ the population


def _side_pairs(house: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """The sides of a house under the grid outline, each with the squared outline's side of
    the same name; a side only one outline has is left out."""
    grid, squared = house["grid"], house["squared"]
    if grid.get("refused") or squared.get("refused"):
        return []
    other = {s["side"]: s for s in squared["sides"]}
    return [(s, other[s["side"]]) for s in grid["sides"] if s["side"] in other]


def _quantiles(values: Sequence[float]) -> dict[str, float | None]:
    if not values:
        return {"median": None, "p90": None, "max": None}
    v = sorted(values)
    return {
        "median": statistics.median(v),
        "p90": v[min(len(v) - 1, math.ceil(0.9 * len(v)) - 1)],
        "max": v[-1],
    }


def population_summary(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Over the houses drafted under both outlines: how far the two outlines' readings of one
    side's ground lie apart, how the sides fall about today's line under each, and, per setup,
    the sides it gives their own height, the sides whose height the outline moves, and what it
    does to level houses."""
    both = {n: h for n, h in houses.items() if _side_pairs(h)}
    pairs = [(n, g, q) for n, h in both.items() for g, q in _side_pairs(h)]
    at = fc.SIDE_GRADE_MIN_M

    def over(side: Mapping[str, Any], reading: str = STRIP) -> bool:
        g = side["grade_m"][reading]
        return g is not None and abs(g) >= at

    apart: dict[str, Any] = {}
    for reading in READINGS:
        d = [
            abs(g["grade_m"][reading] - q["grade_m"][reading])
            for _, g, q in pairs
            if g["grade_m"][reading] is not None and q["grade_m"][reading] is not None
        ]
        apart[reading] = {
            "sides": len(d),
            **_quantiles(d),
            "over_0_1": sum(v > 0.1 for v in d),
            "over_0_25": sum(v > 0.25 for v in d),
        }
    line_counts = {
        "pairs": len(pairs),
        "over_grid": sum(over(g) for _, g, _ in pairs),
        "over_squared": sum(over(q) for _, _, q in pairs),
        "over_both": sum(over(g) and over(q) for _, g, q in pairs),
        "grid_only": sorted(f"{n}-{g['side']}" for n, g, q in pairs if over(g) and not over(q)),
        "squared_only": sorted(f"{n}-{g['side']}" for n, g, q in pairs if over(q) and not over(g)),
    }

    def area_change(n: str) -> float | None:
        g, q = both[n]["grid"].get("roof_area_m2"), both[n]["squared"].get("roof_area_m2")
        return None if not g or q is None else 100.0 * (float(q) / float(g) - 1.0)

    # The sides the outline alone takes across today's line, with how far the outline itself
    # moved there: its roof area and the side's bearing.
    line_counts["flips"] = [
        {
            "side": f"{n}-{g['side']}",
            "grid_m": g["grade_m"][STRIP],
            "squared_m": q["grade_m"][STRIP],
            "area_change_pct": area_change(n),
            "turned_deg": abs(
                (float(g["azimuth_deg"]) - float(q["azimuth_deg"]) + 180.0) % 360.0 - 180.0
            ),
        }
        for n, g, q in pairs
        if over(g) != over(q)
    ]
    bands = {
        o: {
            "sides": sum(len(h[o]["sides"]) for h in both.values()),
            "0.4 to 0.5": sum(
                1
                for h in both.values()
                for s in h[o]["sides"]
                if s["grade_m"][STRIP] is not None and 0.4 <= abs(s["grade_m"][STRIP]) < 0.5
            ),
            "0.5 to 0.6": sum(
                1
                for h in both.values()
                for s in h[o]["sides"]
                if s["grade_m"][STRIP] is not None and 0.5 <= abs(s["grade_m"][STRIP]) < 0.6
            ),
            "no ground": sum(
                1 for h in both.values() for s in h[o]["sides"] if s["grade_m"][STRIP] is None
            ),
        }
        for o in OUTLINES
    }
    level = {
        n
        for n, h in both.items()
        if all(
            s["grade_m"][STRIP] is not None and abs(s["grade_m"][STRIP]) < LEVEL_M
            for o in OUTLINES
            for s in h[o]["sides"]
        )
    }
    per_setup = []
    for setup in setups():
        name = label(setup)
        moved = []
        for _, g, q in pairs:
            a, b = float(g["heights_m"][name]), float(q["heights_m"][name])
            # Each against its own outline's building height, so a moved eave is not counted.
            ga, qa = float(g["heights_m"][BUILDING]), float(q["heights_m"][BUILDING])
            moved.append(abs((a - ga) - (b - qa)) / max(qa, 1e-9) * 100.0)
        own = [
            abs(float(s["heights_m"][name]) - float(s["heights_m"][BUILDING]))
            for h in both.values()
            for s in h[TODAY_OUTLINE]["sides"]
        ]
        level_moves = [
            abs(float(s["heights_m"][name]) - float(s["heights_m"][BUILDING]))
            for n in level
            for s in both[n][TODAY_OUTLINE]["sides"]
        ]
        changed = [v for v in own if v > 1e-9]
        against = [
            abs(float(s["heights_m"][name]) - float(s["heights_m"][label(TODAY)]))
            for h in both.values()
            for s in h[TODAY_OUTLINE]["sides"]
        ]
        unlike = [v for v in against if v > 1e-9]
        per_setup.append(
            {
                "setup": name,
                "reading": setup[0],
                "rule": setup[1],
                "sides_own": len(changed),
                "houses_own": sum(
                    any(
                        abs(float(s["heights_m"][name]) - float(s["heights_m"][BUILDING])) > 1e-9
                        for s in h[TODAY_OUTLINE]["sides"]
                    )
                    for h in both.values()
                ),
                "own_median_m": statistics.median(changed) if changed else None,
                "outline_moves": sum(v > MOVED_PCT for v in moved),
                "outline_moves_pct": 100.0 * sum(v > MOVED_PCT for v in moved) / max(len(moved), 1),
                "outline_move_p90_pct": _quantiles(moved)["p90"],
                "level_sides": len(level_moves),
                "level_moved": sum(v > LEVEL_MOVE_M for v in level_moves),
                "level_moved_pct": 100.0
                * sum(v > LEVEL_MOVE_M for v in level_moves)
                / max(len(level_moves), 1),
                "level_largest_m": max(level_moves, default=None),
                "against_today": len(unlike),
                "against_today_m": _quantiles(unlike),
            }
        )
    seconds = {
        k: statistics.median(float(h[TODAY_OUTLINE]["seconds"][k]) for h in both.values())
        for k in ("today", "all_readings")
    }
    eaves = [
        abs(float(h["grid"]["eave_main_m"]) - float(h["squared"]["eave_main_m"]))
        for h in both.values()
    ]
    grounds = [
        abs(float(h["grid"]["ground_m"]) - float(h["squared"]["ground_m"])) for h in both.values()
    ]
    turned = [
        abs((float(g["azimuth_deg"]) - float(q["azimuth_deg"]) + 180.0) % 360.0 - 180.0)
        for _, g, q in pairs
    ]
    return {
        "houses": len(houses),
        "drafted_both": len(both),
        "sides": len(pairs),
        "apart_m": apart,
        "line": line_counts,
        "bands": bands,
        "level_houses": len(level),
        "eave_apart_m": _quantiles(eaves),
        "ground_apart_m": _quantiles(grounds),
        "sides_turned_deg": _quantiles(turned),
        "setups": per_setup,
        "seconds_per_house": seconds,
    }


# ------------------------------------------------------------------ the adopt rule


def line_of(rule: str) -> float | None:
    """The one line a rule has, or ``None`` (a ramp, every side, the two-line rule)."""
    return next((at for at in LINES_M if rule == line(at)), None)


def adopt(
    dev: Sequence[Mapping[str, Any]],
    heldout: Sequence[Mapping[str, Any]],
    population: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Every setup against :data:`RULE`'s adopt lines, under the squared outline."""
    a = RULE["adopt"]
    o = TODAY_OUTLINE
    today = label(TODAY)
    pop = {p["setup"]: p for p in population["setups"]}
    rows = [*dev, *heldout]
    level = [r for r in rows if not r["sloped"]]
    held_level = [r for r in heldout if not r["sloped"]]
    sloped = [r for r in rows if r["sloped"]]

    def mean_abs(some: Sequence[Mapping[str, Any]], name: str) -> float | None:
        return statistics.fmean(abs(float(r[o]["pct"][name])) for r in some) if some else None

    def size(r: Mapping[str, Any], reading: str) -> float | None:
        g = r[o]["grade_m"][reading]
        return None if g is None else abs(float(g))

    out = []
    for setup in setups():
        reading, rule = setup
        name = label(setup)
        slope_pcts = {r["wall"]: float(r[o]["pct"][name]) for r in sloped}
        mine, base = mean_abs(held_level, name), mean_abs(held_level, today)
        worse = max(
            (abs(float(r[o]["pct"][name])) - abs(float(r[o]["pct"][today])) for r in level),
            default=0.0,
        )
        at = line_of(rule)
        gap = population["apart_m"][reading]["p90"]
        margin = True
        if at is not None:
            margin = gap is not None and all(
                (v := size(r, reading)) is not None and v >= at + gap for r in sloped
            )
            margin = margin and all((v := size(r, reading)) is None or v <= at - gap for r in level)
        checks = {
            "sloped": len(slope_pcts) == len(SLOPED)
            and all(abs(v) <= a["sloped_within_pct"] for v in slope_pcts.values()),
            "margin": bool(margin),
            "level": worse <= a["level_worst_points"]
            and mine is not None
            and base is not None
            and mine <= base + a["heldout_level_worse_points"],
            "steadier": pop[name]["outline_moves"] < pop[today]["outline_moves"],
            "level_houses": pop[name]["level_moved_pct"] <= a["level_houses_moved_pct"],
            "seconds": population["seconds_per_house"]["all_readings"] <= a["seconds_per_house"],
        }
        out.append(
            {
                "setup": name,
                "reading": reading,
                "rule": rule,
                "sloped_pct": slope_pcts,
                "sloped_grade_m": {r["wall"]: r[o]["grade_m"][reading] for r in sloped},
                "heldout_level_mean_abs_pct": mine,
                "level_worst_worse_points": worse,
                "outlines_apart_p90_m": gap,
                "outline_moves": pop[name]["outline_moves"],
                "level_moved_pct": pop[name]["level_moved_pct"],
                "checks": checks,
                # Today's setup cannot pass: it is never steadier than itself.
                "passes": all(checks.values()),
            }
        )
    return out


def pick(verdicts: Sequence[Mapping[str, Any]]) -> str | None:
    """Among the setups that pass, the one nearest today's: today's reading first, then the
    readings in :data:`READINGS`' order; within a reading the highest line, then the rules in
    :data:`RULES`' order."""
    passing = [v for v in verdicts if v["passes"]]
    if not passing:
        return None

    def key(v: Mapping[str, Any]) -> tuple[int, int, float, int]:
        rule = str(v["rule"])
        at = line_of(rule)
        return (
            READINGS.index(str(v["reading"])),
            0 if at is not None else 1,
            -(at or 0.0),
            RULES.index(rule),
        )

    return str(min(passing, key=key)["setup"])


# ------------------------------------------------------------------ the reports


def _f(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:+.{digits}f}"


def _u(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def walls_markdown(doc: Mapping[str, Any]) -> str:
    today = label(TODAY)
    lines = [
        f"# The {doc['half']} half: {len(doc['rows'])} main walls",
        "",
        "Error is the setup less the truth, as a percentage of the truth.",
        "",
        "| Wall | Truth m | Ground beside it, grid / squared, m | Today's rule, grid | "
        "Today's rule, squared | Building's height, squared | Every side its own, squared |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in doc["rows"]:
        lines.append(
            f"| {r['wall']} | {r['truth_m']:.2f} | {_f(r['grid']['grade_m'][STRIP], 2)} / "
            f"{_f(r['squared']['grade_m'][STRIP], 2)} | {_f(r['grid']['pct'][today])} | "
            f"{_f(r['squared']['pct'][today])} | {_f(r['squared']['pct'][BUILDING])} | "
            f"{_f(r['squared']['pct'][label((STRIP, ALWAYS))])} |"
        )
    for outline in OUTLINES:
        for group in ("all", "level", "sloped"):
            rows = doc["tables"][outline][group]
            if not rows:
                continue
            lines += [
                "",
                f"## {outline} outline, {group} walls ({rows[0]['walls']})",
                "",
                "| Setup | Mean absolute error % | Mean error % | Worst % (wall) | Within 5 % |",
                "|---|---|---|---|---|",
            ]
            for t in rows:
                lines.append(
                    f"| {t['setup']} | {t['mean_abs_pct']:.1f} | {_f(t['mean_pct'])} | "
                    f"{_f(t['worst_pct'])} ({t['worst_wall']}) | {t['within_5']} |"
                )
    return "\n".join(lines) + "\n"


def population_markdown(doc: Mapping[str, Any]) -> str:
    s = doc["summary"]
    ln = s["line"]
    lines = [
        f"# {s['drafted_both']} of {s['houses']} houses drafted under both outlines, "
        f"{s['sides']} sides",
        "",
        f"Over today's line under the grid outline: {ln['over_grid']}; under the squared: "
        f"{ln['over_squared']}; under both: {ln['over_both']}. Grid only: "
        f"{len(ln['grid_only'])}; squared only: {len(ln['squared_only'])}.",
        f"Level houses (every side under {LEVEL_M} m, both outlines): {s['level_houses']}.",
        "",
        "| Reading | Sides | The two outlines apart, median / 90th / largest, m | "
        "Over 0.1 m | Over 0.25 m |",
        "|---|---|---|---|---|",
    ]
    for reading, a in s["apart_m"].items():
        lines.append(
            f"| {reading} | {a['sides']} | {_u(a['median'])} / {_u(a['p90'])} / {_u(a['max'])} | "
            f"{a['over_0_1']} | {a['over_0_25']} |"
        )
    lines += [
        "",
        "| Side across today's line under one outline only | Ground, grid / squared, m | "
        "Roof area, squared against grid % | Side's bearing turned, degrees |",
        "|---|---|---|---|",
    ]
    for f in ln["flips"]:
        lines.append(
            f"| {f['side']} | {_u(f['grid_m'])} / {_u(f['squared_m'])} | "
            f"{_f(f['area_change_pct'])} | {f['turned_deg']:.1f} |"
        )
    lines += [
        "",
        "| Setup | Sides given their own height | Houses | Median change m | Sides the "
        "outline moves over 5 % | Level houses: sides moved over 0.15 m (largest m) | Sides "
        "unlike today's | Unlike today's by, median / 90th / largest, m |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for p in s["setups"]:
        by = p["against_today_m"]
        apart = "-" if by["max"] is None else "/".join(f"{by[k]:.2f}" for k in by)
        largest = "-" if p["level_largest_m"] is None else f"{p['level_largest_m']:.2f}"
        lines.append(
            f"| {p['setup']} | {p['sides_own']} | {p['houses_own']} | {_u(p['own_median_m'])} | "
            f"{p['outline_moves']} ({p['outline_moves_pct']:.1f} %) | {p['level_moved']} of "
            f"{p['level_sides']} ({largest}) | {p['against_today']} | {apart} |"
        )
    return "\n".join(lines) + "\n"


def report_markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        "# Each side's ground under the squared outline: the frozen rule's verdict",
        "",
        f"Rule {doc['rule_sha256'][:12]}, frozen at {doc['frozen_commit']}.",
        "",
        "| Setup | Sloped walls % | Held-out other walls, mean absolute % | Worst other "
        "wall against today, points | Sides the outline moves | Level houses moved % | Passes |",
        "|---|---|---|---|---|---|---|",
    ]
    for v in doc["verdicts"]:
        slopes = ", ".join(f"{k} {_f(p)}" for k, p in sorted(v["sloped_pct"].items()))
        failed = [k for k, ok in v["checks"].items() if not ok]
        lines.append(
            f"| {v['setup']} | {slopes} | {_u(v['heldout_level_mean_abs_pct'], 1)} | "
            f"{_f(v['level_worst_worse_points'])} | {v['outline_moves']} | "
            f"{v['level_moved_pct']:.1f} | "
            f"{'yes' if v['passes'] else ('no: ' + ', '.join(failed) if failed else 'today')} |"
        )
    lines += ["", f"Picked: {doc['picked'] or 'none'}."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ stages


def _houses_for(
    walls: Sequence[se.Wall], points_dir: Path, settings: Settings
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
    rec.dataset(se.WALLS, name="side_eaves/walls_v1")
    if (args.street / "scores.json").is_file():
        rec.input("street_scores", args.street / "scores.json")
    halves = half(main_walls(args.street))
    walls = [w for w in main_walls(args.street) if halves[w.house] == args.half]
    mine = _houses_for(walls, args.points, settings)
    rows = scored_walls(walls, mine, args.street)
    for r in rows:
        rec.case(r["wall"], "passed", detail={"squared": r["squared"]["pct"][label(TODAY)]})
    doc = {
        "half": args.half,
        "rule_sha256": rule_hash(),
        "halves": halves,
        "rows": rows,
        "tables": tables(rows),
        "houses": mine,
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
        rec.case(name, "passed", detail={o: got[o].get("code") for o in OUTLINES})
    summary = population_summary(houses)
    doc = {"rule_sha256": rule_hash(), "summary": summary, "houses": houses}
    _write(args.out / "population.json", doc)
    (args.out / "population.md").write_text(population_markdown(doc), encoding="utf-8")
    print(
        f"{summary['drafted_both']} of {summary['houses']} drafted under both outlines: "
        f"{args.out / 'population.md'}"
    )
    rec.finish({"houses": summary["houses"], "drafted_both": summary["drafted_both"]})
    return 0


def run_freeze(args: argparse.Namespace) -> int:
    path = args.root / "frozen.json"
    if path.is_file():
        print(f"already frozen: {path}")
        return 2
    here = Path(__file__).resolve().parent
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=here, capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "evals/side_ground.py"],
        cwd=here.parent,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if dirty:
        print("refused: commit evals/side_ground.py before freezing")
        return 2
    _write(path, {"rule": RULE, "rule_sha256": rule_hash(), "commit": commit})
    print(f"frozen at {commit[:10]}: {path}")
    return 0


def run_report(args: argparse.Namespace) -> int:
    frozen = _read(args.root / "frozen.json")
    if frozen["rule_sha256"] != rule_hash():
        print("refused: the rule is not the frozen one")
        return 2
    dev = _read(args.dev / "walls.json")
    heldout = _read(args.heldout / "walls.json")
    population = _read(args.population / "population.json")
    verdicts = adopt(dev["rows"], heldout["rows"], population["summary"])
    doc = {
        "rule_sha256": rule_hash(),
        "frozen_commit": frozen["commit"],
        "verdicts": verdicts,
        "picked": pick(verdicts),
        "tables": tables([*dev["rows"], *heldout["rows"]]),
    }
    args.out.mkdir(parents=True, exist_ok=True)
    _write(args.out / "report.json", doc)
    (args.out / "report.md").write_text(report_markdown(doc), encoding="utf-8")
    print(f"picked: {doc['picked'] or 'none'}: {args.out / 'report.md'}")
    return 0


def _steady(value: Any) -> Any:
    """A run's document without its timings."""
    if isinstance(value, Mapping):
        return {k: _steady(v) for k, v in value.items() if not str(k).startswith("seconds")}
    if isinstance(value, list):
        return [_steady(v) for v in value]
    return value


def same_run(a: Any, b: Any) -> bool:
    return bool(_steady(a) == _steady(b))


def run_compare(args: argparse.Namespace) -> int:
    name = args.file
    same = same_run(_read(args.a / name), _read(args.b / name))
    print(f"{name}: {'the same but for the seconds' if same else 'DIFFERENT'}")
    return 0 if same else 1


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    root = DATA / "verification" / COMPONENT / VERSION
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=root)
    sub = parser.add_subparsers(dest="stage", required=True)
    walls = sub.add_parser("walls")
    walls.add_argument("--half", choices=HALVES, required=True)
    walls.add_argument("--out", type=Path, required=True)
    walls.add_argument("--points", type=Path, default=se.HABS_POINTS)
    walls.add_argument("--street", type=Path, default=se.STREET_RUN)
    population = sub.add_parser("population")
    population.add_argument("--out", type=Path, required=True)
    population.add_argument("--limit", type=int, default=None)
    sub.add_parser("freeze")
    report = sub.add_parser("report")
    for name in ("dev", "heldout", "population", "out"):
        report.add_argument(f"--{name}", type=Path, required=True)
    compare = sub.add_parser("compare")
    compare.add_argument("a", type=Path)
    compare.add_argument("b", type=Path)
    compare.add_argument("--file", default="walls.json")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stages = {
        "walls": run_walls,
        "population": run_population,
        "freeze": run_freeze,
        "report": run_report,
        "compare": run_compare,
    }
    return stages[args.stage](args)


__all__ = [
    "READINGS",
    "RULE",
    "RULES",
    "adopt",
    "box_grades",
    "half",
    "line_of",
    "main_walls",
    "opposite",
    "pick",
    "plane_grades",
    "population_summary",
    "read_house",
    "rule_height",
    "same_run",
    "side_grounds",
    "table",
    "wall_row",
]

if __name__ == "__main__":
    raise SystemExit(main())
