"""``python -m evals.outline_sources``: every roof-outline source side by side and combined, by
how dense the laser survey is (EVAL_REPORT 172).

Section 128 compared every source for the outline once, on the outline the product drew then.
Section 172 built a fourth lidar outline (``GEO_LIDAR_OUTLINE=squared``,
:func:`basis.geo.outline.squared_outline`) and asks again, on the same houses, which source
or combination gives the most accurate and cleanest roof outline, and how that changes when
the laser survey is sparse. Free: cached public points, the SAM 3 masks section 128 paid for
(``$BASIS_EVAL_DATA_DIR/predictions/outline_sam_2026-12-10``), the footprints on record
section 154 stored; no model is called and nothing is fetched.

The sources, per house:

* **Laser** (the product's own shell, :func:`basis.geo.shell.derive_kept` with the product's
  settings: one piece, old classes read, wall planes dropped, the published datum move, the
  roof kept to the footprint on record where it is larger): ``grid`` (today's default),
  ``alpha``, ``fitted`` and ``squared``.
* **SAM 3 on an overhead photograph**: the phrases "house" and "roof" on the county's 3-inch
  photograph and on the public 0.6 m photograph (NAIP), and on Google Earth's straight-down
  close view for the measured houses (its lengths corrected for the roof's height, section
  128.4).
* **The footprint on record** (USA Structures; the federal layer the product stores).

The combinations (:func:`combinations`): SAM 3's mask placed by the squared laser outline
(position from the laser, shape from the photograph), placed and sized by it (and its area),
squared along the laser's direction and placed; the squared laser outline with each edge moved
onto the photograph's edge where the photograph has one beside it; the squared laser outline
checked against the footprint on record (where they do not overlap, the photograph's outline
placed by the laser instead); the footprint on record placed by the laser; and one that
chooses by density (under a density line the photograph's squared outline placed by the laser,
above it the squared laser outline).

**Density.** Each county house is read as surveyed (about 9 to 32 roof points a square metre)
and again with its points thinned at random to 8, 4 and 2 roof points a square metre (three
seeds each), so every source is scored by density band on the same houses and the same truth.
Thinning at random is not a sparse survey's pattern (that is in rows); the six measured houses
are surveyed at 3.6 to 45 points a square metre and are reported by their own density.

Stages: ``fairfax`` (the county houses, ``--part k/n``), ``habs`` (the measured houses),
``pictures`` (the numbered picture sheets) and ``report`` (the tables, the run record).

Usage (from ``backEnd/``)::

    uv run python -m evals.outline_sources fairfax --out DIR [--part 0/4]
    uv run python -m evals.outline_sources habs --out DIR
    uv run python -m evals.outline_sources pictures --out DIR --houses ffx01,ffx09
    uv run python -m evals.outline_sources report --out DIR

The county houses are private homes: every file goes under the private data directory.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.errors.codes import E
from basis.geo import datum, shell, structures
from basis.geo import outline as ol
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import outline_sam as osam
from evals import outline_shape as osh
from evals import site_truth as st

COMPONENT: Final = "squared_outline"
VERSION: Final = "v1"
LIDAR: Final = ("grid", "alpha", "fitted", "squared")
#: ``shell.derive`` as the gather calls it (config defaults on main at the time of writing).
SETTINGS: Final[dict[str, Any]] = {"pieces": "one", "old_classes": "read", "wall_planes": "drop"}
KEEP: Final = "larger"
#: The roof densities (points a square metre) the county houses are thinned to.
THIN_TO: Final = (8.0, 4.0, 2.0)
THIN_SEEDS: Final = (11, 12, 13)
#: Density bands (roof points a square metre), lowest first.
BANDS: Final = ((0.0, 3.0), (3.0, 6.0), (6.0, 12.0), (12.0, 24.0), (24.0, math.inf))
#: The density lines the density-chosen combination is tried at.
DENSITY_LINES: Final = (3.0, 6.0)
#: The least overlap of the squared laser outline with the footprint on record before the
#: photograph's outline is used instead (the 0.5 of the ISPRS correspondence rule).
FOOTPRINT_OVERLAP: Final = 0.5
#: How far from a laser edge the photograph's edge may be for the edge to move onto it, and
#: the share of the edge it must run along.
SNAP_REACH_M: Final = 1.5
SNAP_SHARE: Final = 0.6
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT
#: The sources and combinations, in the order the tables list them, with plain names.
NAMES: Final[dict[str, str]] = {
    "grid": "Laser: today's default (cells traced)",
    "alpha": "Laser: alpha shape",
    "fitted": "Laser: fitted lines (section 139)",
    "squared": "Laser: squared (new)",
    "sam_house": 'Photo: SAM 3 "house" on the county 3-inch photo',
    "sam_roof": 'Photo: SAM 3 "roof" on the county 3-inch photo',
    "sam_house_sq": 'Photo: SAM 3 "house", squared along its own direction',
    "naip_house": 'Photo: SAM 3 "house" on the public 0.6 m photo (NAIP)',
    "google_roof": 'Photo: SAM 3 "roof" on Google Earth\'s close view (height-corrected)',
    "google_house": 'Photo: SAM 3 "house" on Google Earth\'s close view (height-corrected)',
    "footprint": "Footprint on record (USA Structures)",
    "sam@squared": "Both: SAM 3 shape, placed by the squared laser outline",
    "sam@squared+size": "Both: SAM 3 shape, placed and sized by the squared laser outline",
    "samsq@squared": "Both: SAM 3 squared along the laser's direction, placed by the laser",
    "squared>sam": "Both: squared laser, each edge moved onto the photo's edge beside it",
    "squared|footprint": "Both: squared laser; where it misses the footprint, SAM 3 placed",
    "footprint@squared": "Both: footprint on record, placed by the squared laser outline",
    "naip@squared": "Both: SAM 3 on NAIP squared along the laser, placed by the laser",
    **{
        f"by density {line:g}": f"Both: under {line:g} pts/m2 SAM 3 squared and placed, "
        "else squared laser"
        for line in DENSITY_LINES
    },
}

Ring = list[tuple[float, float]]


# ------------------------------------------------------------------ the laser


def thinned(points: shell.ShellPoints, keep: float, seed: int) -> shell.ShellPoints:
    """The points with each kept at random with probability ``keep`` (every class alike)."""
    if keep >= 1.0:
        return points
    chosen = np.random.default_rng(seed).random(points.x.size) < keep
    return shell.ShellPoints(
        points.x[chosen],
        points.y[chosen],
        points.z[chosen],
        points.cls[chosen],
        points.return_number[chosen],
        points.number_of_returns[chosen],
        points.project,
    )


def laser(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    footprint: Mapping[str, Any] | None,
    methods: Sequence[str] = LIDAR,
) -> dict[str, shell.Shell]:
    """The product's shell under each outline method (the roof kept to the footprint on record
    where it is larger, as ``GEO_SHELL_KEEP=larger`` does)."""
    shift = datum.lidar_shift_m(lat, lon)
    out: dict[str, shell.Shell] = {}
    for m in methods:
        kept = shell.derive_kept(
            points, lon, lat, box, footprint, when=KEEP, shift_m=shift, outline=m, **SETTINGS
        )
        out[m] = kept.shell
    return out


def drafted(s: shell.Shell) -> bool:
    """Whether the shell hands a study an outline (not refused, not under trees)."""
    refused = (E.GEO_SHELL_NO_BUILDING, E.GEO_SHELL_NO_GROUND, E.GEO_SHELL_UNDER_TREES)
    return len(s.roof_outline_m) >= 3 and s.code not in refused


def density(s: shell.Shell) -> float | None:
    """Roof points a square metre of the building's cells."""
    if not s.roof_plan_m2 or not s.building_points:
        return None
    return s.building_points / s.roof_plan_m2


# ------------------------------------------------------------------ combinations


def placed(shape: Ring, onto: Ring) -> Ring:
    """``shape`` moved (not turned, not sized) to overlap ``onto`` best."""
    if len(shape) < 3 or len(onto) < 3:
        return []
    de, dn, _ = osam.ring_shift(onto, shape)
    return oe.shifted(shape, de, dn)


def sized(shape: Ring, onto: Ring) -> Ring:
    """``shape`` placed on ``onto`` and scaled about its centre to ``onto``'s area."""
    moved = placed(shape, onto)
    if not moved:
        return []
    a, b = ol.signed_area(moved), ol.signed_area(onto)
    if a <= 0 or b <= 0:
        return []
    k = math.sqrt(b / a)
    cx, cy = oe.centroid(moved)
    return [(cx + (x - cx) * k, cy + (y - cy) * k) for x, y in moved]


def squared_along(shape: Ring, laser_ring: Ring) -> Ring:
    """``shape`` with every edge on the laser outline's two directions
    (:func:`basis.geo.outline.regularize`)."""
    if len(shape) < 3:
        return []
    theta = (
        ol.dominant_direction(laser_ring) if len(laser_ring) >= 3 else ol.dominant_direction(shape)
    )
    return ol.regularize(shape, theta)


def snapped(
    ring: Ring, photo: Ring, reach: float = SNAP_REACH_M, share: float = SNAP_SHARE
) -> Ring:
    """``ring`` with each edge moved, parallel to itself, onto the photograph's outline where
    that runs beside it (within ``reach``, along ``share`` of the edge): the median of the
    photograph's boundary across the edge. The corners are the moved lines' crossings. The
    ring itself where the result is not a simple counter-clockwise ring."""
    r = ol.ccw(ring)
    if len(r) < 3 or len(photo) < 3:
        return r
    p = np.asarray(r, dtype=np.float64)
    samples = oe.sample_boundary(np.asarray(ol.ccw(photo), dtype=np.float64), 0.1)
    n = len(p)
    lines: list[tuple[np.ndarray, np.ndarray, float]] = []
    for k in range(n):
        a, b = p[k], p[(k + 1) % n]
        d = b - a
        length = float(np.hypot(*d))
        if length == 0:
            return r
        t = d / length
        nrm = np.array([t[1], -t[0]])  # outward (the roof is on the left)
        off = float(a @ nrm)
        along = (samples - a) @ t
        across = samples @ nrm - off
        near = (along > 0.1 * length) & (along < 0.9 * length) & (np.abs(across) <= reach)
        covered = np.unique(np.floor(along[near] / 0.25)).size * 0.25
        if covered >= share * 0.8 * length:
            off += float(np.median(across[near]))
        lines.append((t, nrm, off))
    out: Ring = []
    for k in range(n):
        (_, n1, o1), (_, n2, o2) = lines[k - 1], lines[k]
        den = float(n1[0] * n2[1] - n1[1] * n2[0])
        if abs(den) < 1e-9:
            return r
        out.append((float((o1 * n2[1] - o2 * n1[1]) / den), float((n1[0] * o2 - n2[0] * o1) / den)))
    return out if ol.is_simple_ccw(out) else r


def combinations(rings: Mapping[str, Ring], house_density: float | None) -> dict[str, Ring]:
    """Every combination of :data:`NAMES` this house's rings allow (an empty ring: none)."""
    sq = rings.get("squared") or []
    sam = rings.get("sam_house") or []
    out: dict[str, Ring] = {}
    out["sam@squared"] = placed(sam, sq)
    out["sam@squared+size"] = sized(sam, sq)
    samsq = squared_along(sam, sq) if sq else []
    out["samsq@squared"] = placed(samsq, sq)
    out["squared>sam"] = snapped(sq, sam) if sq and sam else []
    fp = rings.get("footprint") or []
    if sq:
        miss = bool(fp) and oe.iou(sq, fp) < FOOTPRINT_OVERLAP
        out["squared|footprint"] = (out["samsq@squared"] or sq) if miss else sq
    else:
        out["squared|footprint"] = []
    out["footprint@squared"] = placed(fp, sq)
    naip = rings.get("naip_house") or []
    out["naip@squared"] = placed(squared_along(naip, sq), sq) if sq and naip else []
    for line in DENSITY_LINES:
        sparse = house_density is not None and house_density < line
        pick = out["samsq@squared"] if sparse and out["samsq@squared"] else sq
        out[f"by density {line:g}"] = pick
    return {k: v for k, v in out.items() if len(v) >= 3}


# ------------------------------------------------------------------ the photographs


def photo_rings(
    folder: Path, asks: Sequence[str] = ("phrase:house", "phrase:roof")
) -> dict[str, Ring]:
    """SAM 3's picked mask for each phrase on one stored picture, as rings in the pin's metres
    (production's mask-to-ring, :func:`evals.outline_sam.answers`). Empty where not stored."""
    if not (folder / "sam.json").is_file():
        return {}
    sam = json.loads((folder / "sam.json").read_text(encoding="utf-8"))
    view = json.loads((folder / "view.json").read_text(encoding="utf-8"))
    got = {a.ask["id"]: a for a in osam.answers(sam, view)}
    return {k: got[k].ring for k in asks if k in got and len(got[k].ring) >= 3}


def scaled(ring: Ring, factor: float) -> Ring:
    """The ring scaled about its centre (lengths times ``factor``)."""
    if len(ring) < 3:
        return []
    cx, cy = oe.centroid(ring)
    return [(cx + (x - cx) * factor, cy + (y - cy) * factor) for x, y in ring]


# ------------------------------------------------------------------ the county houses


def footprints(path: Path) -> dict[str, dict[str, Any]]:
    """The footprints on record section 154 stored, by house."""
    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    return {k: v for k, v in doc.items() if isinstance(v, dict) and v.get("outline")}


def local(record_: Mapping[str, Any] | None, lon: float, lat: float) -> Ring:
    if not record_ or len(record_.get("outline") or []) < 3:
        return []
    return ol.ccw(oe.local_ring(record_["outline"], lon, lat))


def score_ring(ring: Ring, truth: Ring) -> dict[str, float]:
    """The shape against the county's outline (:func:`evals.outline_shape.shape`)."""
    got = osh.shape(ring, truth)
    return {k: float(v) for k, v in got.items()}


def fairfax_house(
    h: osh.House, fp: Mapping[str, Any] | None, sam_dir: Path
) -> dict[str, Any] | None:
    """One county house: every source and combination as surveyed and thinned, scored."""
    started = time.monotonic()
    native = laser(h.points, h.lon, h.lat, h.box, fp)
    g = native["grid"]
    if not drafted(g):
        return {"left_out": "the shell drafted no outline"}
    today = [(float(x), float(y)) for x, y in g.roof_outline_m]
    inter = oe.intersection_area(today, h.reference)
    if inter < 0.5 * ol.signed_area(h.reference) or inter < 0.5 * ol.signed_area(today):
        return {"left_out": "today's outline and the county's do not correspond"}
    photos: dict[str, Ring] = {}
    county = photo_rings(sam_dir / h.id / "county")
    if "phrase:house" in county:
        photos["sam_house"] = county["phrase:house"]
        photos["sam_house_sq"] = ol.regularize(
            county["phrase:house"], ol.dominant_direction(county["phrase:house"])
        )
    if "phrase:roof" in county:
        photos["sam_roof"] = county["phrase:roof"]
    naip = photo_rings(sam_dir / h.id / "naip", ("phrase:house",))
    if "phrase:house" in naip:
        photos["naip_house"] = naip["phrase:house"]
    fp_ring = local(fp, h.lon, h.lat)
    if fp_ring:
        photos["footprint"] = fp_ring

    def read(shells: Mapping[str, shell.Shell]) -> dict[str, Any]:
        rings: dict[str, Ring] = {
            m: [(float(x), float(y)) for x, y in s.roof_outline_m]
            for m, s in shells.items()
            if drafted(s)
        }
        d = density(shells["grid"])
        rings.update(photos)
        rings.update(combinations(rings, d))
        return {
            "density": d,
            "drawn_as": {m: s.outline_method for m, s in shells.items()},
            "kept": {m: s.kept_to_footprint for m, s in shells.items()},
            "rings": rings,
            "scores": {k: score_ring(r, h.reference) for k, r in rings.items()},
        }

    reads: dict[str, Any] = {"native": read(native)}
    d0 = reads["native"]["density"]
    for target in THIN_TO:
        if d0 is None or target >= d0:
            continue
        for seed in THIN_SEEDS:
            shells = laser(thinned(h.points, target / d0, seed), h.lon, h.lat, h.box, fp)
            if drafted(shells["grid"]):
                reads[f"thin {target:g} seed {seed}"] = read(shells)
            else:
                reads[f"thin {target:g} seed {seed}"] = {"refused": shells["grid"].code}
    return {
        "truth": h.reference,
        "truth_corners": float(oe.corners(h.reference)),
        "footprint": fp_ring,
        "reads": reads,
        "seconds": time.monotonic() - started,
    }


# ------------------------------------------------------------------ the measured houses


def plan_measures(ring: Sequence[tuple[float, float]], unit: float) -> dict[str, float]:
    """Area, perimeter and the smallest rectangle's long and short side, times ``unit``
    (``unit`` squared for the area)."""
    r = [(float(x), float(y)) for x, y in ring]
    box = ol.min_area_rectangle(np.asarray(r))
    sides = (
        sorted((math.dist(box[k], box[(k + 1) % 4]) for k in range(2)), reverse=True)
        if len(box) == 4
        else [math.nan, math.nan]
    )
    return {
        "area": abs(ol.signed_area(r)) * unit * unit,
        "perimeter": oe.perimeter(r) * unit,
        "long": sides[0] * unit,
        "short": sides[1] * unit,
    }


def habs_house(house: mt.House, folder: Path, sam_house: Path) -> dict[str, Any] | None:
    """One measured house: each laser outline (and what the shell reads from it), the
    photograph's and the footprint's outlines, and the combinations, against the drawings."""
    if not (folder / "points.npz").is_file():
        return None
    meta = json.loads((folder / "points.json").read_text(encoding="utf-8"))
    lon, lat = house.location.lon, house.location.lat
    box = osh._box(meta)
    fp: dict[str, Any] | None = None
    if (folder / "structures.json").is_file():
        feats = json.loads((folder / "structures.json").read_text(encoding="utf-8"))
        found = structures.pick(feats.get("features") or [], (lon, lat))
        fp = structures.as_record(found) if found is not None else None
    shells = laser(measure_points.load_points(folder), lon, lat, box, fp)
    rings: dict[str, Ring] = {
        m: [(float(x), float(y)) for x, y in s.roof_outline_m]
        for m, s in shells.items()
        if drafted(s)
    }
    truths = {k: v.value for k, v in mt.truths(house).items()}
    plan = house.roof.outline if house.roof is not None else None
    truth_plan = plan_measures(mt.vertices(plan)[:-1], 1.0) if plan else None
    notes: dict[str, Any] = {}
    hj = sam_house / "house.json"
    if hj.is_file():
        sh = osam.House.from_json(json.loads(hj.read_text(encoding="utf-8")))
        got = photo_rings(sam_house / "google")
        cap, terrain = sh.meta.get("capture") or {}, sh.meta.get("terrain_m")
        g = shells["grid"]
        eave = g.eave_main_m if g.eave_main_m is not None else g.eave_m
        factor = (
            osam.height_factor(cap["range_m"], cap["ground_alt_m"], terrain, eave)
            if cap and terrain is not None and eave is not None
            else None
        )
        notes["google_factor"] = factor
        if factor is not None:
            for ask, key in (("phrase:roof", "google_roof"), ("phrase:house", "google_house")):
                if ask in got:
                    rings[key] = scaled(got[ask], factor)
    fp_ring = local(fp, lon, lat)
    if fp_ring:
        rings["footprint"] = fp_ring
    photo = rings.get("google_house") or rings.get("google_roof") or []
    both = dict(rings)
    both["sam_house"] = photo  # the combinations take the house's photograph outline
    combos = combinations(both, density(shells["grid"]))
    combos.pop("naip@squared", None)
    rings.update(combos)
    measured = {k: plan_measures(r, M_TO_FT) for k, r in rings.items() if len(r) >= 3}
    shell_reads = {
        m: {
            "perimeter_ft": None if s.perimeter_m is None else s.perimeter_m * M_TO_FT,
            "long_side_ft": None if s.long_side_m is None else s.long_side_m * M_TO_FT,
            "wall_area_gross_sf": None if s.wall_face_m2 is None else s.wall_face_m2 * SQM_TO_SF,
            "gutter_ft": None if s.gutter_m is None else s.gutter_m * M_TO_FT,
            "eave_height_ft": None if s.eave_main_m is None else s.eave_main_m * M_TO_FT,
            "roof_area_sf": None if s.roof_area_m2 is None else s.roof_area_m2 * SQM_TO_SF,
            "code": s.code,
            "drawn_as": s.outline_method,
            "kept": s.kept_to_footprint,
            "corners": len(s.roof_outline_m),
        }
        for m, s in shells.items()
    }
    return {
        "standing": house.standing.status,
        "density": density(shells["grid"]),
        "truths": truths,
        "truth_plan": truth_plan,
        "measured": measured,
        "corners": {k: len(r) for k, r in rings.items()},
        "shell": shell_reads,
        "rings": rings,
        "notes": notes,
    }


# ------------------------------------------------------------------ tables


def band_of(d: float | None) -> str:
    if d is None:
        return "unknown"
    for lo, hi in BANDS:
        if lo <= d < hi:
            return f"{lo:g} to {hi:g}" if math.isfinite(hi) else f"{lo:g} and over"
    return "unknown"


def _mean(v: Sequence[float]) -> float | None:
    return statistics.fmean(v) if v else None


def fairfax_rows(
    houses: Mapping[str, Mapping[str, Any]], which: Callable[[str], bool]
) -> list[dict[str, Any]]:
    """One row a source: every read ``which`` accepts, pooled over houses (the native read
    and each thinned copy), with the paired IoU against the squared laser outline's."""
    rows = []
    order = [k for k in NAMES]
    for cid in order:
        iou, dist, area, per, long_, corners, truth_c, right, pair = (
            [],
            [],
            [],
            [],
            [],
            [],
            [],
            [],
            [],
        )
        missing = 0
        houses_with = set()
        for hid, h in houses.items():
            for rid, r in (h.get("reads") or {}).items():
                if not which(rid) or "scores" not in r:
                    continue
                sc = r["scores"].get(cid)
                if sc is None:
                    missing += 1
                    continue
                houses_with.add(hid)
                iou.append(sc["iou"])
                dist.append(sc["dist_mean_m"])
                area.append(sc["area_pct"])
                per.append(sc["perimeter_pct"])
                long_.append(sc["long_side_pct"])
                corners.append(sc["corners"])
                truth_c.append(h["truth_corners"])
                right.append(sc["right_angle_share"])
                base = r["scores"].get("squared")
                if base is not None:
                    pair.append((base["iou"], sc["iou"]))
        if not iou:
            continue
        row: dict[str, Any] = {
            "id": cid,
            "name": NAMES[cid],
            "reads": len(iou),
            "houses": len(houses_with),
            "no_outline": missing,
            "iou_mean": _mean(iou),
            "iou_median": statistics.median(iou),
            "iou_worst": min(iou),
            "dist_mean_m": _mean(dist),
            "area_signed": _mean(area),
            "area_abs": _mean([abs(v) for v in area]),
            "perimeter_signed": _mean(per),
            "perimeter_abs": _mean([abs(v) for v in per]),
            "long_abs": _mean([abs(v) for v in long_]),
            "corners": _mean(corners),
            "truth_corners": _mean(truth_c),
            "right_angles": _mean(right),
        }
        if cid != "squared" and pair:
            row["iou_vs_squared"] = oe.paired([a for a, _ in pair], [b for _, b in pair])
        rows.append(row)
    return rows


def density_of_read(h: Mapping[str, Any], rid: str) -> float | None:
    r = (h.get("reads") or {}).get(rid) or {}
    d = r.get("density")
    return None if d is None else float(d)


def band_table(houses: Mapping[str, Mapping[str, Any]], ids: Sequence[str]) -> list[dict[str, Any]]:
    """Each source's IoU and area error by the band of the read's own density."""
    rows = []
    for lo, hi in BANDS:
        label = band_of(lo)
        for cid in ids:
            iou, area, corners, refused, total = [], [], [], 0, 0
            for h in houses.values():
                for r in (h.get("reads") or {}).values():
                    if "refused" in r:
                        continue
                    d = r.get("density")
                    if d is None or not (lo <= d < hi):
                        continue
                    total += 1
                    sc = r["scores"].get(cid)
                    if sc is None:
                        refused += 1
                        continue
                    iou.append(sc["iou"])
                    area.append(sc["area_pct"])
                    corners.append(sc["corners"])
            if total == 0:
                continue
            rows.append(
                {
                    "band": label,
                    "id": cid,
                    "reads": total,
                    "scored": len(iou),
                    "iou_mean": _mean(iou),
                    "iou_worst": min(iou) if iou else None,
                    "area_signed": _mean(area),
                    "area_abs": _mean([abs(v) for v in area]),
                    "corners": _mean(corners),
                }
            )
    return rows


def refusals(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per thinning level: reads the shell refused, and reads where each laser method fell
    back to the cells' outline (drawn as grid)."""
    out: dict[str, dict[str, int]] = {}
    for h in houses.values():
        for rid, r in (h.get("reads") or {}).items():
            level = rid.split(" seed ")[0]
            row = out.setdefault(
                level, {"reads": 0, "refused": 0, **{f"{m} fell back": 0 for m in LIDAR[1:]}}
            )
            row["reads"] += 1
            if "refused" in r:
                row["refused"] += 1
                continue
            for m in LIDAR[1:]:
                if (r.get("drawn_as") or {}).get(m) != m:
                    row[f"{m} fell back"] += 1
    return out


HABS_TRUTHS: Final = (
    "perimeter_ft",
    "long_side_ft",
    "wall_area_gross_sf",
    "gutter_ft",
    "eave_height_ft",
    "roof_area_sf",
)


def habs_rows(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The roof outline against the drawn roof plan (area, perimeter, long and short side), and
    what the shell reads from each laser outline against the drawings."""
    plan_rows = []
    for cid in NAMES:
        per_house: dict[str, dict[str, float]] = {}
        for hid, h in houses.items():
            tp, got = h.get("truth_plan"), (h.get("measured") or {}).get(cid)
            if not tp or not got:
                continue
            per_house[hid] = {
                k: 100 * (got[k] - tp[k]) / tp[k] for k in ("area", "perimeter", "long", "short")
            }
            per_house[hid]["corners"] = float((h.get("corners") or {}).get(cid, 0))
        if per_house:
            plan_rows.append({"id": cid, "name": NAMES[cid], "houses": per_house})
    shell_rows = []
    for m in LIDAR:
        for q in HABS_TRUTHS:
            errs = {}
            for hid, h in houses.items():
                want = h["truths"].get(q)
                got = ((h.get("shell") or {}).get(m) or {}).get(q)
                if want and got is not None:
                    errs[hid] = 100 * (got - want) / want
            if errs:
                shell_rows.append(
                    {
                        "id": m,
                        "quantity": q,
                        "n": len(errs),
                        "signed": _mean(list(errs.values())),
                        "abs": _mean([abs(v) for v in errs.values()]),
                        "houses": errs,
                    }
                )
    return {"plan": plan_rows, "shell": shell_rows}


def _f(v: Any, digits: int = 1) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return (
        f"{v:+.{digits}f}" if isinstance(v, float) and digits == 1 and v < 0 else f"{v:.{digits}f}"
    )


def render_fairfax(rows: Sequence[Mapping[str, Any]], title: str) -> str:
    out = [
        f"### {title}\n",
        "| Source | Reads (houses) | No outline | IoU mean / median / worst "
        "| Boundary distance mean (m) "
        "| Area signed / abs % | Perimeter signed / abs % | Long side abs % | Corners (county's) "
        "| Right angles | IoU less the squared laser's (95 %) |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        pm = r.get("iou_vs_squared")
        out.append(
            f"| {r['name']} | {r['reads']} ({r['houses']}) | {r['no_outline']} | "
            f"{r['iou_mean']:.3f} / {r['iou_median']:.3f} / {r['iou_worst']:.3f} | "
            f"{r['dist_mean_m']:.2f} | {r['area_signed']:+.1f} / {r['area_abs']:.1f} | "
            f"{r['perimeter_signed']:+.1f} / {r['perimeter_abs']:.1f} | {r['long_abs']:.1f} | "
            f"{r['corners']:.1f} ({r['truth_corners']:.1f}) | {100 * r['right_angles']:.0f} % | "
            + (f"{pm['mean']:+.3f} (+-{pm['ci95']:.3f})" if pm else "")
            + " |"
        )
    return "\n".join(out)


def render_bands(rows: Sequence[Mapping[str, Any]]) -> str:
    out = [
        "| Density band (roof pts/m2) | Source | Reads | Scored | IoU mean / worst "
        "| Area signed / abs % | Corners |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['band']} | {NAMES[r['id']]} | {r['reads']} | {r['scored']} | "
            + (
                f"{r['iou_mean']:.3f} / {r['iou_worst']:.3f} | {r['area_signed']:+.1f} / "
                f"{r['area_abs']:.1f} | {r['corners']:.1f} |"
                if r["scored"]
                else " | | |"
            )
        )
    return "\n".join(out)


def render_habs(doc: Mapping[str, Any], houses: Mapping[str, Mapping[str, Any]]) -> str:
    dens = ", ".join(
        f"{k} {v['density']:.1f}" for k, v in houses.items() if v.get("density") is not None
    )
    out = [
        f"Roof points a square metre: {dens}.\n",
        "**The roof outline against the drawn roof plan** (signed %; houses with a roof plan).\n",
        "| Source | House | Area | Perimeter | Long side | Short side | Corners |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in doc["plan"]:
        for hid, e in r["houses"].items():
            out.append(
                f"| {r['name']} | {hid} | {e['area']:+.1f} | {e['perimeter']:+.1f} | "
                f"{e['long']:+.1f} | {e['short']:+.1f} | {e['corners']:.0f} |"
            )
    out += [
        "\n**What the shell reads from each laser outline, against the drawings**\n",
        "| Outline | Quantity | Houses | Signed % | Abs % | Each house |",
        "|---|---|---|---|---|---|",
    ]
    for r in doc["shell"]:
        each = ", ".join(f"{k} {v:+.1f}" for k, v in r["houses"].items())
        out.append(
            f"| {r['id']} | {r['quantity']} | {r['n']} | {r['signed']:+.1f} | {r['abs']:.1f} "
            f"| {each} |"
        )
    return "\n".join(out)


# ------------------------------------------------------------------ pictures


def _font(size: int) -> Any:
    from PIL import ImageFont

    for path in ("/System/Library/Fonts/HelveticaNeue.ttc", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


COLOURS: Final[dict[str, tuple[int, int, int]]] = {
    "truth": (255, 214, 0),
    "grid": (235, 64, 52),
    "alpha": (255, 140, 0),
    "fitted": (160, 90, 220),
    "squared": (40, 150, 255),
    "sam_house": (230, 60, 200),
    "samsq@squared": (0, 200, 120),
    "squared>sam": (0, 220, 220),
}


def sheet(
    photo: Path,
    frame: osam.Frame,
    panels: Sequence[tuple[str, Sequence[tuple[str, Ring]], Sequence[str]]],
    out: Path,
    *,
    dots: np.ndarray | None = None,
    crop_m: float = 32.0,
    centre: tuple[float, float] = (0.0, 0.0),
    title: str = "",
) -> None:
    """A numbered picture sheet: one panel a step, each the photograph cropped round the house
    with the rings drawn and the panel's lines of numbers under it."""
    from PIL import Image, ImageDraw

    base = Image.open(photo).convert("RGB")
    cx, cy = frame.to_px(*centre)
    half = crop_m / 2 / frame.pixel_m
    box = (int(cx - half), int(cy - half), int(cx + half), int(cy + half))
    size = 520
    tiles = []
    for n, (head, rings, lines) in enumerate(panels, start=1):
        im = base.crop(box).resize((size, size))
        dr = ImageDraw.Draw(im)
        k = size / (box[2] - box[0])

        def px(e: float, nn: float, k: float = k) -> tuple[float, float]:
            x, y = frame.to_px(e, nn)
            return ((x - box[0]) * k, (y - box[1]) * k)

        if dots is not None and head.lower().startswith("the laser dots"):
            for e, nn in dots:
                x, y = px(float(e), float(nn))
                dr.ellipse((x - 1.6, y - 1.6, x + 1.6, y + 1.6), fill=(255, 255, 255))
        for name, ring in rings:
            if len(ring) < 3:
                continue
            pts = [px(e, nn) for e, nn in ring]
            dr.line([*pts, pts[0]], fill=COLOURS.get(name, (255, 255, 255)), width=4)
            for x, y in pts:
                dr.ellipse((x - 3, y - 3, x + 3, y + 3), fill=COLOURS.get(name, (255, 255, 255)))
        cap = Image.new("RGB", (size, 40 + 28 * max(1, len(lines))), (250, 250, 248))
        cd = ImageDraw.Draw(cap)
        cd.text((10, 6), f"{n}. {head}", font=_font(24), fill=(15, 45, 35))
        for j, line in enumerate(lines):
            cd.text((10, 40 + 28 * j), line, font=_font(19), fill=(40, 40, 40))
        tile = Image.new("RGB", (size, size + cap.height), "white")
        tile.paste(im, (0, 0))
        tile.paste(cap, (0, size))
        tiles.append(tile)
    cols = min(3, len(tiles))
    rows_n = math.ceil(len(tiles) / cols)
    th = max(t.height for t in tiles)
    head_h = 60 if title else 0
    page = Image.new("RGB", (cols * (size + 12) + 12, rows_n * (th + 12) + 12 + head_h), "white")
    if title:
        ImageDraw.Draw(page).text((14, 14), title, font=_font(28), fill=(15, 45, 35))
    for i, t in enumerate(tiles):
        page.paste(t, (12 + (i % cols) * (size + 12), head_h + 12 + (i // cols) * (th + 12)))
    out.parent.mkdir(parents=True, exist_ok=True)
    page.save(out, quality=90)


# ------------------------------------------------------------------ the command line


def _data() -> Path:
    return Path(os.environ.get("BASIS_EVAL_DATA_DIR", str(Path.home() / "basis-eval-data")))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = _data()
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("stage", choices=("fairfax", "habs", "pictures", "report"))
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--fairfax", type=Path, default=data / "site_truth" / "lidar")
    p.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    p.add_argument("--habs", type=Path, default=data / "measure_truth" / "geo")
    p.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    p.add_argument("--sam", type=Path, default=data / "predictions" / "outline_sam_2026-12-10")
    p.add_argument(
        "--footprints",
        type=Path,
        default=data / "lidar_coverage" / "keep_2026-12-15" / "run1" / "structures_fairfax.json",
    )
    p.add_argument("--houses", default="")
    p.add_argument("--part", default="")
    return p.parse_args(argv)


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    names = {s.strip() for s in args.houses.split(",") if s.strip()}
    suffix = f"_{args.part.replace('/', 'of')}" if args.part else ""
    if args.stage == "fairfax":
        fps = footprints(args.footprints)
        houses = [
            h
            for h in osh.fairfax_houses(args.fairfax, args.fairfax_truth)
            if not names or h.id in names
        ]
        if args.part:
            k, n = (int(v) for v in args.part.split("/"))
            houses = [h for i, h in enumerate(houses) if i % n == k]
        done: dict[str, Any] = {}
        for h in houses:
            got = fairfax_house(h, fps.get(h.id), args.sam / "fairfax")
            if got is not None:
                done[h.id] = got
                print(h.id, got.get("left_out") or f"{got['seconds']:.0f} s", flush=True)
        _write(args.out / f"fairfax{suffix}.json", done)
        return 0
    if args.stage == "habs":
        out: dict[str, Any] = {}
        for house in mt.load_all(args.habs_truth):
            if names and house.id not in names:
                continue
            got = habs_house(house, args.habs / house.id, args.sam / "habs" / house.id)
            if got is not None:
                out[house.id] = got
                print(house.id, house.standing.status, flush=True)
        _write(args.out / "habs.json", out)
        return 0
    if args.stage == "pictures":
        return pictures(args, names)
    return report(args)


def load_parts(out: Path, stem: str) -> dict[str, Any]:
    doc: dict[str, Any] = {}
    for f in sorted(out.glob(f"{stem}*.json")):
        doc.update(json.loads(f.read_text(encoding="utf-8")))
    return doc


def report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out / "report", harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    fair = {k: v for k, v in load_parts(args.out, "fairfax").items() if "reads" in v}
    left = {k: v["left_out"] for k, v in load_parts(args.out, "fairfax").items() if "left_out" in v}
    habs = load_parts(args.out, "habs")
    native = fairfax_rows(fair, lambda rid: rid == "native")
    thin = {
        f"{t:g}": fairfax_rows(fair, lambda rid, t=t: rid.startswith(f"thin {t:g} "))  # type: ignore[misc]
        for t in THIN_TO
    }
    ids = [c for c in NAMES if c not in ("google_roof", "google_house")]
    bands = band_table(fair, ids)
    refused = refusals(fair)
    hab = habs_rows(habs)
    doc = {
        "native": native,
        "thinned": thin,
        "bands": bands,
        "refusals": refused,
        "left_out": left,
        "habs": hab,
        "densities": {k: v["reads"]["native"]["density"] for k, v in fair.items()},
    }
    _write(args.out / "report" / "tables.json", doc)
    text = [
        "# Roof outline sources side by side (EVAL_REPORT 172)\n",
        f"County houses scored: {len(fair)}; left out: "
        + (", ".join(f"{k} ({v})" for k, v in left.items()) or "none")
        + "\n",
        render_fairfax(native, "County houses as surveyed"),
    ]
    for t, rows in thin.items():
        text.append(
            "\n"
            + render_fairfax(
                rows, f"County houses thinned to {t} roof points a square metre (3 seeds)"
            )
        )
    text.append("\n### By density band (every read)\n\n" + render_bands(bands))
    text.append(
        "\n### Refusals and fall-backs by thinning level\n\n| Level | Reads | Shell refused | "
        + " | ".join(f"{m} fell back to the cells" for m in LIDAR[1:])
        + " |\n|---|---|---|"
        + "---|" * (len(LIDAR) - 1)
    )
    for level, r in refused.items():
        text.append(
            f"| {level} | {r['reads']} | {r['refused']} | "
            + " | ".join(str(r[f"{m} fell back"]) for m in LIDAR[1:])
            + " |"
        )
    text.append("\n## Measured houses\n\n" + render_habs(hab, habs))
    (args.out / "report" / "tables.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    print("\n".join(text))
    for r in native:
        rec.case(
            f"fairfax/native/{r['id']}",
            "passed",
            detail={"reads": r["reads"], "iou": r["iou_mean"]},
        )
    for t, rows in thin.items():
        for r in rows:
            rec.case(
                f"fairfax/thin{t}/{r['id']}",
                "passed",
                detail={"reads": r["reads"], "iou": r["iou_mean"]},
            )
    for r in hab["shell"]:
        rec.case(f"habs/{r['id']}/{r['quantity']}", "passed", detail={"n": r["n"], "abs": r["abs"]})
    rec.finish({"fairfax_houses": len(fair), "habs_houses": len(habs), "calls": 0, "cost_usd": 0.0})
    return 0


def pictures(args: argparse.Namespace, names: set[str]) -> int:
    """The numbered sheets: mo1222 (public) on Google's close view, and the county houses
    named (private: the sheets stay under the private data directory)."""
    habs = load_parts(args.out, "habs")
    fair = load_parts(args.out, "fairfax")
    folder = args.out / "pictures"
    if "mo1222" in habs:
        h = habs["mo1222"]
        view_dir = args.sam / "habs" / "mo1222" / "google"
        view = json.loads((view_dir / "view.json").read_text(encoding="utf-8"))
        frame = osam.Frame(**view["frame_prepared"])
        tp = h["truth_plan"]
        panels: list[tuple[str, Sequence[tuple[str, Ring]], Sequence[str]]] = []
        house = {x.id: x for x in mt.load_all(args.habs_truth)}["mo1222"]
        sub = args.habs / "mo1222"
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        b = osh.build(
            measure_points.load_points(sub), house.location.lon, house.location.lat, osh._box(meta)
        )
        dots = b.roof_xy if b is not None else None
        sq = h["rings"].get("squared") or []
        centre = oe.centroid(sq) if sq else (0.0, 0.0)
        panels.append(
            (
                "The laser dots on the roof",
                [],
                [
                    f"{len(dots) if dots is not None else 0} roof dots, "
                    f"{h['density']:.1f} a square metre",
                    f"Drawn roof plan: {tp['area']:.0f} sq ft, perimeter {tp['perimeter']:.0f} ft",
                ],
            )
        )
        labels = {
            "grid": "Today's default: the cells traced",
            "alpha": "Alpha shape round the dots",
            "fitted": "Fitted lines (section 139)",
            "squared": "Squared (new)",
            "google_house": "SAM 3 on Google's photo",
            "samsq@squared": "SAM 3 squared, placed by laser",
        }
        for cid, head in labels.items():
            got = h["measured"].get(cid)
            if not got:
                continue
            e = {k: 100 * (got[k] - tp[k]) / tp[k] for k in ("area", "perimeter", "long", "short")}
            colour_name = "sam_house" if cid == "google_house" else cid
            panels.append(
                (
                    head,
                    [(colour_name, h["rings"][cid])],
                    [
                        f"area {got['area']:.0f} sq ft ({e['area']:+.1f} %), "
                        f"perimeter {e['perimeter']:+.1f} %",
                        f"long side {e['long']:+.1f} %, short side {e['short']:+.1f} %, "
                        f"{h['corners'][cid]} corners",
                    ],
                )
            )
        sheet(
            view_dir / "prepared.jpg",
            frame,
            panels,
            folder / "mo1222_sources.jpg",
            dots=dots,
            centre=centre,
            crop_m=34.0,
            title=(
                "mo1222 (HABS, public): each way of drawing the roof outline, "
                "against the drawn roof plan"
            ),
        )
        print(folder / "mo1222_sources.jpg")
    for hid in sorted(names):
        h = fair.get(hid)
        if not h or "reads" not in h:
            continue
        nat = h["reads"]["native"]
        view_dir = args.sam / "fairfax" / hid / "county"
        view = json.loads((view_dir / "view.json").read_text(encoding="utf-8"))
        frame = osam.Frame(**view["frame_prepared"])
        truth = h["truth"]
        panels = [
            (
                "The county's surveyed outline",
                [("truth", truth)],
                [f"{abs(ol.signed_area(truth)):.0f} m2, {int(h['truth_corners'])} corners"],
            )
        ]
        for cid, head in (
            ("grid", "Today's default (laser)"),
            ("squared", "Squared (laser, new)"),
            ("sam_house", "SAM 3 on the county photo"),
            ("samsq@squared", "SAM 3 squared, placed by laser"),
        ):
            sc = nat["scores"].get(cid)
            if sc is None:
                continue
            panels.append(
                (
                    head,
                    [("truth", truth), (cid, nat["rings"][cid])],
                    [
                        f"overlap {sc['iou']:.2f}, area {sc['area_pct']:+.1f} %",
                        f"perimeter {sc['perimeter_pct']:+.1f} %, {int(sc['corners'])} corners",
                    ],
                )
            )
        thin = next(
            (r for rid, r in h["reads"].items() if rid.startswith("thin 2 ") and "scores" in r),
            None,
        )
        if thin is not None and "squared" in thin["scores"]:
            sc = thin["scores"]["squared"]
            panels.append(
                (
                    "Squared, dots thinned to 2 a m2",
                    [("truth", truth), ("squared", thin["rings"]["squared"])],
                    [
                        f"overlap {sc['iou']:.2f}, area {sc['area_pct']:+.1f} %",
                        f"{int(sc['corners'])} corners",
                    ],
                )
            )
        sheet(
            view_dir / "prepared.jpg",
            frame,
            panels,
            folder / f"{hid}_sources.jpg",
            centre=oe.centroid(truth),
            crop_m=34.0,
            title=(
                f"{hid} (private, county photo): the county's outline in yellow; "
                f"density {nat['density']:.0f} dots a m2"
            ),
        )
        print(folder / f"{hid}_sources.jpg")
    return 0


def run(argv: Sequence[str] | None = None) -> int:
    return main(argv)


if __name__ == "__main__":
    sys.exit(main())
