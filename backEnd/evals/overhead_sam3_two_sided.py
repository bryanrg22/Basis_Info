"""``python -m evals.overhead_sam3_two_sided``: two fixes to SAM 3's neighbour-strip check,
measured on section 188's stored SAM 3 answers (EVAL_REPORT 189). No call is made.

Section 188 found that SAM 3's "building" instance at the pin keeps a neighbour's roof apart,
but at the line its development houses chose (30 % of the draft outside) it caught none of the
held-out strip houses, and at 20 % it flagged 9 % of fitting drafts, mostly wings and garages
"building" splits off. Two causes were named, and this harness measures a fix for each:

* **(a) A two-sided measure.** Beside the share of the draft outside SAM 3's building (after
  the same 2 m slide), the share of SAM 3's building the draft leaves out
  (:attr:`basis.domain.measure_drafts.OverheadMeasures.picture_missed`): a draft that is too
  small (h188, trees over half its roof) cannot be seen by the first share alone.
* **(b) Merging wing instances.** Each other "building" instance that overlaps the pin's
  instance or lies within a gap of it is joined into the house's outline (one step, never a
  chain), and one across a clear gap is not. Variants: the gap (0, 0.5, 1 m), a shared edge of
  at least 3 m, instances down to SAM 3's 0.3 score, the footprint on record (section 173: the
  instance mostly inside the footprint of the building at the pin), and the lidar's own ground
  between them (an instance is joined only when the lidar's points along the seam are roof, not
  ground: a wing shares a roof edge, a detached neighbour has a side yard between).
* **(c) Combinations:** every merge variant scored with both sides.

Stages (all free):

* ``score``: every candidate's outline per house and picture (the stored masks, the product's
  :func:`basis.geo.overhead.instance_at` and tracing), both shares for the draft and for
  section 171's planted mistakes, and the seconds of the local work.
* ``choose``: on the development houses only, the rule of section 188 extended to two lines
  (``research.md``): keep the (outside, missed) line pairs that flag at most 1 in 20 fitting
  drafts; take the candidate and pair that catch the most planted neighbour strips, then the
  most planted "third left out", then the higher lines. Written to ``chosen.json``.
* ``heldout``: the held-out houses scored once with ``chosen.json`` (refuses to run twice),
  and every method side by side on the same houses (section 188's one-sided rule, Mask2Former
  of section 175, the Earth outline of section 181).
* ``changes``: a picture of every house and picture where a fix changes the verdict.
* ``percand`` (after ``heldout``, for the record): each candidate's own development choice and
  the held-out houses at it, and how many instances each joining rule joined.
* ``founder``: numbered steps for one house, before and after.

Private homes: every file goes under the private data directory. Usage (from ``backEnd/``)::

    uv run python -m evals.overhead_sam3_two_sided score --out OUT/score
    uv run python -m evals.overhead_sam3_two_sided choose --score OUT/score
    uv run python -m evals.overhead_sam3_two_sided heldout --score OUT/score
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, Final

import numpy as np

from basis.domain import measure_drafts as md
from basis.geo import overhead as ov
from evals import combine_sources as cs
from evals import lidar_coverage as lc
from evals import overhead_sam3 as s3
from evals import record

COMPONENT: Final = "sam3_two_sided"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
ROOT: Final = DATA / "verification" / COMPONENT / VERSION
#: Section 188's stored SAM 3 answers (one prediction per house and picture, three prompts).
SAM3_ROOT: Final = s3.ROOT
SAM3_RUNS: Final = (SAM3_ROOT / "run_full",)
#: The share of the draft outside SAM 3's building at which a draft is flagged (section 188's).
OUTSIDE_LINES: Final = s3.LINES
#: The share of SAM 3's building the draft leaves out at which a draft is flagged; None: the
#: second side off (section 188's one-sided rule).
MISSED_LINES: Final[tuple[float | None, ...]] = (
    0.15,
    0.20,
    0.25,
    0.30,
    0.35,
    0.40,
    0.45,
    0.50,
    0.60,
    None,
)
NOISE_LIMIT: Final = s3.NOISE_LIMIT
PICTURES: Final = s3.PICTURES
STRIP: Final = cs.BREAKS[0]
THIRD: Final = cs.BREAKS[1]
#: The lidar's ground class (ASPRS 2) and how much of the seam may be ground for a join.
GROUND_CLASS: Final = 2
SEAM_GROUND_MAX: Final = 0.25
#: The seam band's least width on the ground (m), so a sharp picture's band holds points.
SEAM_MIN_M: Final = 0.75
#: A join needs at least this many lidar points on the seam to be judged by the lidar.
SEAM_MIN_POINTS: Final = 4
#: The footprint gate: the share of an instance inside the footprint on record (grown by
#: :data:`FOOTPRINT_GROW_M` for the picture's registration).
FOOTPRINT_SHARE: Final = 0.5
FOOTPRINT_GROW_M: Final = 1.0


@dataclass(frozen=True, slots=True)
class Merge:
    """How other instances join the pin's: within ``gap_m`` (0: touching or overlapping), along
    a shared edge of at least ``contact_m``, scored at least ``min_score``, and passing the
    footprint or lidar gate. ``gap_m`` None: no joining (section 188's outline)."""

    gap_m: float | None
    contact_m: float = 0.0
    min_score: float = 0.5
    gate: str | None = None  # None, "footprint" or "lidar"


@dataclass(frozen=True, slots=True)
class Candidate:
    id: str
    merge: Merge
    name: str


CANDIDATES: Final = (
    Candidate("building", Merge(None), 'section 188: the "building" instance at the pin'),
    Candidate("merge_0", Merge(0.0), "joined: instances touching or overlapping it"),
    Candidate("merge_0.5", Merge(0.5), "joined: instances within 0.5 m"),
    Candidate("merge_1", Merge(1.0), "joined: instances within 1 m"),
    Candidate("merge_0.5_edge3", Merge(0.5, contact_m=3.0), "joined: within 0.5 m, edge 3 m"),
    Candidate("merge_1_edge3", Merge(1.0, contact_m=3.0), "joined: within 1 m, edge 3 m"),
    Candidate("merge_1_s0.3", Merge(1.0, min_score=0.3), "joined: within 1 m, scores to 0.3"),
    Candidate("merge_1_footprint", Merge(1.0, gate="footprint"), "within 1 m, on the footprint"),
    Candidate("merge_1_lidar", Merge(1.0, gate="lidar"), "within 1 m, lidar roof on the seam"),
)


# ------------------------------------------------------------------ the outline, joined


@dataclass(frozen=True, slots=True)
class Other:
    """Another instance beside the pin's: its index, score, the gap (m, 0 touching or
    overlapping), the shared edge (m), its area outside the pin's part (m2)."""

    index: int
    score: float
    gap_m: float
    contact_m: float
    area_m2: float


def others_beside(
    instances: Sequence[tuple[float, Any]], part: Any, k: int, ground_px: float, reach_m: float
) -> list[tuple[Other, Any]]:
    """Every instance but the pin's (``k``) with a pixel within ``reach_m`` of the pin's part,
    nearest first, with its mask less the pin's part."""
    from scipy import ndimage

    dist = ndimage.distance_transform_edt(~part)
    out: list[tuple[Other, Any]] = []
    for j, (score, mask) in enumerate(instances):
        if j == k:
            continue
        rest = mask & ~part
        if not rest.any():
            continue
        if (mask & part).any():
            gap_px = 0.0
        else:
            gap_px = max(0.0, float(dist[rest].min()) - 1.0)
        if gap_px * ground_px > reach_m:
            continue
        band = rest & (dist <= gap_px + 1.5)
        out.append(
            (
                Other(
                    j,
                    round(float(score), 4),
                    round(gap_px * ground_px, 3),
                    round(float(band.sum()) * ground_px, 2),
                    round(float(rest.sum()) * ground_px**2, 1),
                ),
                rest,
            )
        )
    out.sort(key=lambda o: (o[0].gap_m, o[0].index))
    return out


def joined(part: Any, masks: Sequence[Any], gap_px: float) -> Any:
    """The pin's part with ``masks`` joined, bridged across gaps up to ``gap_px`` (a closing of
    the union by a disc of that diameter), holes filled."""
    from scipy import ndimage

    union = part.copy()
    for m in masks:
        union |= m
    if gap_px > 0:
        r = int(math.ceil(gap_px / 2.0)) + 1
        yy, xx = np.ogrid[-r : r + 1, -r : r + 1]
        disc = (xx * xx + yy * yy) <= r * r
        pad = np.pad(union, r)
        union = ndimage.binary_closing(pad, structure=disc)[r:-r, r:-r] | union
    labels, _ = ndimage.label(union)
    rows, cols = np.nonzero(part)
    keep = labels == labels[rows[0], cols[0]]
    return np.asarray(ndimage.binary_fill_holes(keep), dtype=bool)


Gate = Callable[[Other, Any], tuple[bool, dict[str, Any]]]


def outline_joined(
    doc: Mapping[str, Any], merge: Merge, gate: Gate | None = None
) -> dict[str, Any]:
    """The outline record of the "building" instance at the pin with the instances ``merge``
    joins, or why there is none; ``joined`` lists each instance looked at and whether it was
    joined. ``gate``: the footprint or lidar test of an instance (its record and mask on the
    sent picture's pixels)."""
    t0 = time.perf_counter()
    base: dict[str, Any] = {"picture": doc["picture"], "segmenter": "sam3"}
    none = ov._none_of(base, t0)
    low = min(0.5, merge.min_score)
    every = s3.instances_of(doc, s3.Candidate("all", ("building",), low, ""))
    kept = [i for i in every if i[0] >= 0.5]
    if not kept:
        return none("no roof in the picture")
    cut = s3.load_cut(doc)
    height, width = kept[0][1].shape
    at = ov.rescaled(cut, width, height) if (width, height) != cut.image.size else cut
    found = ov.instance_at(kept, at.row, at.col, ov.PIN_REACH_M / at.ground_px)
    if found is None:
        return none(f"no roof in the picture within {ov.PIN_REACH_M:g} m of the pin")
    part, dist_px, k_kept = found
    k = next(i for i, x in enumerate(every) if x[1] is kept[k_kept][1])
    looked: list[dict[str, Any]] = []
    if merge.gap_m is not None:
        add, widest = [], 0.0
        for o, rest in others_beside(every, part, k, at.ground_px, merge.gap_m):
            ok = o.contact_m >= merge.contact_m and o.score >= merge.min_score
            why: dict[str, Any] = {}
            if ok and gate is not None:
                ok, why = gate(o, rest)
            looked.append({**asdict(o), "joined": ok, **why})
            if ok:
                add.append(every[o.index][1])
                widest = max(widest, o.gap_m / at.ground_px)
        if add:
            part = joined(part, add, widest)
    got = ov._traced(at, part, dist_px, base, none, t0)
    got["joined"] = looked
    got["pixel_size_m"] = round(at.ground_px, 4)
    got["local_seconds"] = round(time.perf_counter() - t0, 4)
    return got


# ------------------------------------------------------------------ the gates


def footprint_gate(
    doc: Mapping[str, Any], footprint: Sequence[Sequence[float]] | None
) -> Gate | None:
    """An instance joins only when at least :data:`FOOTPRINT_SHARE` of it lies inside the
    footprint on record at the pin, grown by :data:`FOOTPRINT_GROW_M`. None with no footprint
    (nothing then joins: the gate cannot say)."""
    from PIL import Image, ImageDraw
    from scipy import ndimage

    if not footprint:
        return None
    sw, sh = doc["sent"]
    ground = doc["cut"]["ground_px"] * doc["cut"]["size"][0] / sw
    img = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(img).polygon(s3.to_sent_px(doc, footprint), fill=1)
    fp = np.asarray(img, dtype=bool)
    grow = int(round(FOOTPRINT_GROW_M / ground))
    if grow > 0:
        fp = ndimage.binary_dilation(fp, iterations=grow)

    def gate(o: Other, rest: Any) -> tuple[bool, dict[str, Any]]:
        if rest.shape != fp.shape:
            return False, {"footprint_share": None}
        share = float((rest & fp).sum()) / max(1, int(rest.sum()))
        return share >= FOOTPRINT_SHARE, {"footprint_share": round(share, 3)}

    return gate


def lidar_gate(
    doc: Mapping[str, Any],
    part_of: Callable[[], Any],
    points: Any | None,
    shift_m: tuple[float, float],
    slide_m: tuple[float, float],
) -> Gate | None:
    """An instance joins only when the lidar's points on the seam between it and the pin's
    part (near both, inside the two with the gap between them bridged) are not ground: at
    most :data:`SEAM_GROUND_MAX` of them ASPRS ground, with at least
    :data:`SEAM_MIN_POINTS` points (fewer: not joined, the lidar cannot say). The points are
    moved by the gather's datum shift and by the slide that puts the picture's outline on the
    lidar draft (the picture's registration), then placed on the sent picture's pixels."""
    from scipy import ndimage

    if points is None or not len(points.x):
        return None
    c = doc["cut"]
    sw, sh = doc["sent"]
    fx, fy = sw / c["size"][0], sh / c["size"][1]
    ground = c["ground_px"] / math.sqrt(fx * fy)
    lat = _lat_of(doc)
    k = math.cos(math.radians(lat))
    # Lidar -> picture: the datum shift puts the points on the draft's frame; the picture sits
    # ``slide_m`` away from the draft (the overhead check moves the picture by +slide onto it).
    x = points.x + (shift_m[0] - slide_m[0]) / k
    y = points.y + (shift_m[1] - slide_m[1]) / k
    col = ((x - c["x0"]) / c["merc_px"] * fx).astype(int)
    row = ((c["y0"] - y) / c["merc_py"] * fy).astype(int)
    inside = (col >= 0) & (col < sw) & (row >= 0) & (row < sh)
    col, row, cls = col[inside], row[inside], points.cls[inside]
    part = part_of()
    d_part = ndimage.distance_transform_edt(~part)

    def gate(o: Other, rest: Any) -> tuple[bool, dict[str, Any]]:
        d_rest = ndimage.distance_transform_edt(~rest)
        width = max(o.gap_m / ground + 1.5, SEAM_MIN_M / ground)
        # Near both and inside the two joined (the gap between them bridged): the seam
        # itself, not the yard at either end of it.
        inside = joined(part, [rest], o.gap_m / ground)
        seam = (d_part <= width) & (d_rest <= width) & inside
        on = seam[row, col]
        n = int(on.sum())
        if n < SEAM_MIN_POINTS:
            return False, {"seam_points": n, "seam_ground": None}
        g = float((cls[on] == GROUND_CLASS).sum()) / n
        return g <= SEAM_GROUND_MAX, {"seam_points": n, "seam_ground": round(g, 3)}

    return gate


def _lat_of(doc: Mapping[str, Any]) -> float:
    from basis.geo.geometry import from_mercator

    c = doc["cut"]
    return from_mercator(c["x0"], c["y0"])[1]


# ------------------------------------------------------------------ scoring (free)


def two_sided(roof: Sequence[Sequence[float]], rec: Mapping[str, Any]) -> dict[str, float] | None:
    m = md.overhead_measures({"roof_outline": [list(p) for p in roof]}, rec)
    if m is None:
        return None
    return {
        "outside": round(m.draft_outside, 4),
        "missed": round(m.picture_missed, 4),
        "move_m": round(m.move_m, 3),
    }


def slide_of(roof: Sequence[Sequence[float]], rec: Mapping[str, Any]) -> tuple[float, float]:
    """The east and north metres the overhead check moves the picture's outline by onto the
    draft (:func:`basis.domain.measure_drafts.overhead_measures`'s slide)."""
    from basis.geo import polygons

    lon0, lat0 = roof[0]
    g = md._local_m([list(p) for p in roof], lon0, lat0)
    p = md._local_m([list(q) for q in rec["outline"]], lon0, lat0)
    _, (de, dn) = polygons.aligned_iou(g, p, md.OVERHEAD_REACH_M)
    return float(de), float(dn)


def score_rows(
    pictures: Mapping[str, Any],
    houses_meta: Mapping[str, Any],
    runs: Sequence[Path] = SAM3_RUNS,
    only: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Per drafted house, picture and candidate: the outline (or why none), the instances
    looked at, both shares for the draft and each planted mistake, the local seconds."""
    from evals import measure_points

    wanted = None if only is None else set(only)
    rows: dict[str, Any] = {}
    for h, d in sorted(pictures.items()):
        if not d["drafted"] or (wanted is not None and h not in wanted):
            continue
        lon, lat = d["pin"]
        roof = d["roof"]
        planted = s3.planted_of(roof, lon, lat)
        meta = houses_meta.get(h) or {}
        row: dict[str, Any] = {}
        points = None
        for pic in ("public", "google"):
            sam = s3.first_file(runs, h, pic, "sam.json")
            if sam is None:
                continue
            doc = lc._read(sam)
            entry: dict[str, Any] = {
                "pixel_size_m": round(doc["cut"]["ground_px"], 4),
                "call_seconds": doc["seconds"],
                "cost_usd": doc["call"]["cost_usd"],
                "candidates": {},
            }
            first = outline_joined(doc, Merge(None))
            slide = slide_of(roof, first) if first.get("outline") else (0.0, 0.0)
            for cand in CANDIDATES:
                gate: Gate | None = None
                skip = None
                if cand.merge.gate == "footprint":
                    gate = footprint_gate(doc, meta.get("footprint"))
                    if gate is None:
                        skip = "no footprint on record: nothing joined"
                elif cand.merge.gate == "lidar":
                    if points is None and meta.get("points"):
                        points = measure_points.load_points(Path(meta["points"]))
                    if first.get("outline"):
                        de, dn = meta.get("shift") or (0.0, 0.0)
                        gate = lidar_gate(
                            doc,
                            partial(_pin_part, doc),
                            points,
                            (float(de), float(dn)),
                            slide,
                        )
                    if gate is None:
                        skip = "no lidar points stored: nothing joined"
                merge = cand.merge if skip is None else Merge(None)
                rec = outline_joined(doc, merge, gate)
                c: dict[str, Any] = {
                    "code": rec.get("code"),
                    "why": rec.get("why"),
                    "area_m2": rec.get("area_m2"),
                    "joined": rec.get("joined"),
                    "gate_skipped": skip,
                    "local_seconds": rec.get("local_seconds"),
                }
                if rec.get("outline"):
                    t0 = time.perf_counter()
                    c["outline"] = rec["outline"]
                    c["measures"] = two_sided(roof, rec)
                    c["measure_seconds"] = round(time.perf_counter() - t0, 4)
                    c["planted"] = {kk: two_sided(r, rec) for kk, r in planted.items()}
                entry["candidates"][cand.id] = c
            row[pic] = entry
        rows[h] = row
    return rows


def _pin_part(doc: Mapping[str, Any]) -> Any:
    kept = s3.instances_of(doc, s3.Candidate("b", ("building",), 0.5, ""))
    cut = s3.load_cut(doc)
    height, width = kept[0][1].shape
    at = ov.rescaled(cut, width, height) if (width, height) != cut.image.size else cut
    found = ov.instance_at(kept, at.row, at.col, ov.PIN_REACH_M / at.ground_px)
    assert found is not None
    return found[0]


def houses_meta() -> dict[str, Any]:
    """Per coverage house: the footprint on record (section 173), the stored lidar points'
    folder and the gather's datum shift (east, north m)."""
    from evals import draft_shape_check as dsc

    out: dict[str, Any] = {}
    for h, house in dsc.load_houses().items():
        st = house.structure
        out[h] = {
            "footprint": (st or {}).get("outline"),
            "points": str(house.points) if house.points else None,
            "shift": list(house.shift),
        }
    return out


# ------------------------------------------------------------------ judging


def entry_of(row: Mapping[str, Any], pic: str) -> Mapping[str, Any] | None:
    """The row's entry for a picture of the table (``public_sharp``: the public one at 0.16 m
    or finer)."""
    if pic == "public_sharp":
        e = row.get("public")
        if not e or e["pixel_size_m"] > ov.MAX_PIXEL_M:
            return None
        sharp: Mapping[str, Any] = e
        return sharp
    got: Mapping[str, Any] | None = row.get(pic)
    return got


def flagged(m: Mapping[str, float] | None, out_line: float, miss_line: float | None) -> bool | None:
    """The two-sided verdict: the draft outside over ``out_line``, or SAM 3's building left
    out over ``miss_line`` (None: that side off). None with nothing compared."""
    if m is None:
        return None
    return m["outside"] > out_line or (miss_line is not None and m["missed"] > miss_line)


def tally(
    rows: Mapping[str, Any],
    pictures: Mapping[str, Any],
    houses: Iterable[str],
    pic: str,
    cand: str,
    out_line: float,
    miss_line: float | None,
) -> dict[str, Any]:
    """Wrong drafts caught (named), fitting and unclear drafts flagged (named), planted
    mistakes caught on the fitting drafts, over ``houses`` with an outline."""
    res: dict[str, Any] = {
        "out_line": out_line,
        "miss_line": miss_line,
        "wrong": [],
        "n_wrong": 0,
        "fits": [],
        "n_fits": 0,
        "unclear": [],
        "n_unclear": 0,
        "planted": {k: [0, 0] for k in cs.BREAKS},
    }
    for h in sorted(houses):
        if h not in rows:
            continue
        e = entry_of(rows[h], pic)
        if not e:
            continue
        c = e["candidates"][cand]
        v = flagged(c.get("measures"), out_line, miss_line)
        if v is None:
            continue
        reading = pictures[h]["reading"]
        kind = reading if reading in ("wrong", "fits") else "unclear"
        res[f"n_{kind}"] += 1
        if v:
            res[kind].append(h)
        if kind == "fits":
            for k, pm in (c.get("planted") or {}).items():
                pv = flagged(pm, out_line, miss_line)
                if pv is not None:
                    res["planted"][k][1] += 1
                    res["planted"][k][0] += int(pv)
    return res


def choose(rows: Mapping[str, Any], pictures: Mapping[str, Any], pic: str) -> dict[str, Any] | None:
    """The rule written before scoring (research.md), on the development houses only: among
    the candidates and (outside, missed) line pairs that flag at most :data:`NOISE_LIMIT` of
    the fitting drafts, the most planted neighbour strips caught, then the most planted
    "third left out", then the higher outside line, then the higher missed line (None, the
    side off, highest). None when every pair is noisier."""
    dev = [h for h in rows if pictures[h]["split"] == "development"]
    best: tuple[tuple[Any, ...], dict[str, Any]] | None = None
    for cand in CANDIDATES:
        for out_line in OUTSIDE_LINES:
            for miss_line in MISSED_LINES:
                t = tally(rows, pictures, dev, pic, cand.id, out_line, miss_line)
                if not t["n_fits"] or len(t["fits"]) / t["n_fits"] > NOISE_LIMIT:
                    continue
                key = (
                    t["planted"][STRIP][0],
                    t["planted"][THIRD][0],
                    out_line,
                    math.inf if miss_line is None else miss_line,
                    -CANDIDATES.index(cand),
                )
                if best is None or key > best[0]:
                    best = (key, {"candidate": cand.id, **t})
    return None if best is None else best[1]


def choose_one_sided(
    rows: Mapping[str, Any], pictures: Mapping[str, Any], pic: str, cand: str
) -> dict[str, Any] | None:
    """Section 188's rule for one candidate with the second side off (the baseline)."""
    dev = [h for h in rows if pictures[h]["split"] == "development"]
    best = None
    for out_line in OUTSIDE_LINES:
        t = tally(rows, pictures, dev, pic, cand, out_line, None)
        if not t["n_fits"] or len(t["fits"]) / t["n_fits"] > NOISE_LIMIT:
            continue
        key = (t["planted"][STRIP][0], out_line)
        if best is None or key > best[0]:
            best = (key, {"candidate": cand, **t})
    return None if best is None else best[1]


# ------------------------------------------------------------------ stages


def _pictures() -> dict[str, Any]:
    got: dict[str, Any] = lc._read(SAM3_ROOT / "pictures.json")
    return got


def score_stage(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    rec.input("sam3_pictures", SAM3_ROOT / "pictures.json")
    for r in SAM3_RUNS:
        rec.input(f"sam3_run:{r.name}", r / "manifest.json")
    pictures = _pictures()
    meta = houses_meta()
    only = None if args.houses == "all" else args.houses.split(",")
    rows = score_rows(pictures, meta, only=only)
    lc._write(args.out / "rows.json", rows)
    for h, row in rows.items():
        detail = {
            pic: {
                cid: (c.get("measures"), len([j for j in c.get("joined") or [] if j["joined"]]))
                for cid, c in e["candidates"].items()
            }
            for pic, e in row.items()
        }
        rec.case(h, "passed", detail=detail)
    rec.finish({"houses": len(rows), "candidates": [c.id for c in CANDIDATES]})
    return 0


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def choose_stage(args: argparse.Namespace) -> int:
    """The development choice, frozen to ``chosen.json`` before any held-out house is read."""
    score = Path(args.score)
    rows = lc._read(score / "rows.json")
    pictures = _pictures()
    out: dict[str, Any] = {"rows_sha256": _sha_file(score / "rows.json"), "pictures": {}}
    for pic in PICTURES:
        got = choose(rows, pictures, pic)
        base = choose_one_sided(rows, pictures, pic, "building")
        out["pictures"][pic] = {"two_sided": got, "one_sided_188": base}
    sweep: dict[str, Any] = {}
    dev = [h for h in rows if pictures[h]["split"] == "development"]
    for pic in PICTURES:
        for cand in CANDIDATES:
            for out_line in OUTSIDE_LINES:
                for miss_line in MISSED_LINES:
                    t = tally(rows, pictures, dev, pic, cand.id, out_line, miss_line)
                    sweep[f"{pic}|{cand.id}|{out_line}|{miss_line}"] = {
                        "fits": len(t["fits"]),
                        "n_fits": t["n_fits"],
                        "wrong": t["wrong"],
                        "n_wrong": t["n_wrong"],
                        "strips": t["planted"][STRIP],
                        "thirds": t["planted"][THIRD],
                        "moved": t["planted"][cs.BREAKS[2]],
                    }
    lc._write(score / "dev_sweep.json", sweep)
    lc._write(score / "chosen.json", out)
    print(
        json.dumps(
            {
                p: {
                    k: None
                    if v is None
                    else {
                        "candidate": v["candidate"],
                        "out": v["out_line"],
                        "miss": v["miss_line"],
                        "fits": f"{len(v['fits'])}/{v['n_fits']}",
                        "strips": v["planted"][STRIP],
                        "thirds": v["planted"][THIRD],
                    }
                    for k, v in d.items()
                }
                for p, d in out["pictures"].items()
            },
            indent=1,
        )
    )
    return 0


Values = dict[str, Mapping[str, float]]


def method_values(
    rows: Mapping[str, Any], pic: str, cand: str
) -> dict[str, tuple[Mapping[str, float], Mapping[str, Any]]]:
    out: dict[str, tuple[Mapping[str, float], Mapping[str, Any]]] = {}
    for h, row in rows.items():
        e = entry_of(row, pic)
        if not e:
            continue
        c = e["candidates"][cand]
        if c.get("measures"):
            out[h] = (c["measures"], c.get("planted") or {})
    return out


def judged(
    values: Mapping[str, tuple[Mapping[str, float] | None, Mapping[str, Any]]],
    houses: Iterable[str],
    pictures: Mapping[str, Any],
    out_line: float,
    miss_line: float | None,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "out_line": out_line,
        "miss_line": miss_line,
        "houses": 0,
        "wrong": [],
        "n_wrong": 0,
        "fits": [],
        "n_fits": 0,
        "unclear": [],
        "n_unclear": 0,
        "planted": {k: [0, 0] for k in cs.BREAKS},
    }
    for h in sorted(houses):
        if h not in values:
            continue
        m, planted = values[h]
        v = flagged(m, out_line, miss_line)
        if v is None:
            continue
        res["houses"] += 1
        reading = pictures[h]["reading"]
        kind = reading if reading in ("wrong", "fits") else "unclear"
        res[f"n_{kind}"] += 1
        if v:
            res[kind].append(h)
        if kind == "fits":
            for k in cs.BREAKS:
                pv = flagged(planted.get(k), out_line, miss_line)
                if pv is not None:
                    res["planted"][k][1] += 1
                    res["planted"][k][0] += int(pv)
    return res


def _one_sided(vals: Mapping[str, Any]) -> dict[str, Any]:
    """Section 188's stored one-sided values (outside share, planted outside shares) in this
    harness's shape (the second side unknown: it is never read with ``miss_line`` None)."""
    out = {}
    for h, (v, planted) in vals.items():
        if v is None:
            continue
        out[h] = (
            {"outside": v, "missed": 0.0},
            {k: None if p is None else {"outside": p, "missed": 0.0} for k, p in planted.items()},
        )
    return out


def heldout_stage(args: argparse.Namespace) -> int:
    """The held-out houses scored once with the frozen development choice, and every method
    side by side on the same houses."""
    score = Path(args.score)
    target = score / "heldout.json"
    if target.exists():
        print("heldout.json exists: the held-out houses are scored once", file=sys.stderr)
        return 2
    rec = record.EvalRun.begin(
        score.parent / "heldout_run",
        harness=__name__,
        args=args,
        component=COMPONENT,
        version=VERSION,
    )
    rec.input("rows", score / "rows.json")
    rec.input("chosen", score / "chosen.json")
    chosen = lc._read(score / "chosen.json")
    if chosen["rows_sha256"] != _sha_file(score / "rows.json"):
        print("rows.json changed after the choice", file=sys.stderr)
        return 2
    rows = lc._read(score / "rows.json")
    pictures = _pictures()
    held = [h for h in rows if pictures[h]["split"] == "held_out"]
    out: dict[str, Any] = {"chosen": chosen["pictures"], "held_out": {}, "side_by_side": {}}
    for pic in PICTURES:
        ch = chosen["pictures"][pic]
        got: dict[str, Any] = {}
        for which in ("two_sided", "one_sided_188"):
            c = ch.get(which)
            if c is None:
                got[which] = None
                continue
            got[which] = tally(
                rows, pictures, held, pic, c["candidate"], c["out_line"], c["miss_line"]
            )
        out["held_out"][pic] = got
    out["side_by_side"] = side_by_side(rows, pictures, chosen["pictures"])
    lc._write(target, out)
    for pic, got in out["held_out"].items():
        rec.case(pic, "passed", detail={k: v and v["wrong"] for k, v in got.items()})
    rec.finish({"held_out": len(held)})
    print(json.dumps(out["held_out"], indent=1)[:6000])
    return 0


def side_by_side(
    rows: Mapping[str, Any], pictures: Mapping[str, Any], chosen: Mapping[str, Any]
) -> dict[str, Any]:
    """Every method on its own houses at its own lines, and the pairs on the houses both
    compared: the two-sided choice, section 188's one-sided rule, Mask2Former (section 175),
    the Earth outline (section 181)."""
    ms: dict[str, tuple[str, Any, float, float | None]] = {}
    for pic in PICTURES:
        for which in ("two_sided", "one_sided_188"):
            c = chosen[pic].get(which)
            if c is None:
                continue
            ms[f"{which}|{pic}"] = (
                f"SAM 3 {c['candidate']} ({which}), {pic}",
                method_values(rows, pic, c["candidate"]),
                c["out_line"],
                c["miss_line"],
            )
    ms["m2f_public"] = (
        "Mask2Former, public 0.16 m or finer (section 175)",
        _one_sided(s3.m2f_values("public")),
        0.2,
        None,
    )
    ms["earth_1m"] = (
        "Earth outline, reach 1 m (section 181)",
        _one_sided(s3.earth_values("1 m")),
        0.2,
        None,
    )
    out: dict[str, Any] = {"own": {}, "same_houses": {}}
    for mid, (name, vals, lo, lm) in ms.items():
        out["own"][mid] = {"name": name, **judged(vals, vals, pictures, lo, lm)}
    pairs = [
        ("two_sided|public", "one_sided_188|public"),
        ("two_sided|public_sharp", "m2f_public"),
        ("one_sided_188|public_sharp", "m2f_public"),
        ("two_sided|google", "earth_1m"),
        ("one_sided_188|google", "earth_1m"),
        ("two_sided|google", "one_sided_188|google"),
    ]
    for a, b in pairs:
        if a not in ms or b not in ms:
            continue
        houses = set(ms[a][1]) & set(ms[b][1])
        out["same_houses"][f"{a}~{b}"] = {
            "houses": len(houses),
            a: judged(ms[a][1], houses, pictures, ms[a][2], ms[a][3]),
            b: judged(ms[b][1], houses, pictures, ms[b][2], ms[b][3]),
        }
    return out


def _draw_outlines(
    folder: Path,
    roof: Sequence[Sequence[float]],
    outlines: Mapping[str, Sequence[Sequence[float]] | None],
    lines: Sequence[str],
    to: Path,
) -> None:
    s3.COLOURS.setdefault("after", (0, 255, 120))
    s3.COLOURS.setdefault("before", (255, 220, 0))
    s3.draw(folder, roof, outlines, lines, to)


def changes_stage(args: argparse.Namespace) -> int:
    """A picture of every house and picture where the chosen fix's verdict differs from
    section 188's one-sided rule on the same picture (the draft red, section 188's outline
    yellow, the joined outline green)."""
    score = Path(args.score)
    rows = lc._read(score / "rows.json")
    chosen = lc._read(score / "chosen.json")["pictures"]
    pictures = _pictures()
    listed: list[dict[str, Any]] = []
    for pic in PICTURES:
        a, b = chosen[pic].get("two_sided"), chosen[pic].get("one_sided_188")
        if a is None:
            continue
        if b is None:  # section 188 checked nothing on this picture: every flag is new
            b = {"candidate": "building", "out_line": math.inf, "miss_line": None}
        for h, row in rows.items():
            e = entry_of(row, pic)
            if not e:
                continue
            ca, cb = e["candidates"][a["candidate"]], e["candidates"][b["candidate"]]
            va = flagged(ca.get("measures"), a["out_line"], a["miss_line"])
            vb = flagged(cb.get("measures"), b["out_line"], b["miss_line"])
            if b["out_line"] == math.inf and vb is not None:
                vb = None  # not checked
            if bool(va) == bool(vb):
                continue
            item = {
                "house": h,
                "picture": pic,
                "split": pictures[h]["split"],
                "reading": pictures[h]["reading"],
                "after": va,
                "before": vb,
                "after_measures": ca.get("measures"),
                "before_measures": cb.get("measures"),
                "joined": [j for j in ca.get("joined") or [] if j["joined"]],
            }
            listed.append(item)
            src = "google" if pic == "google" else "public"
            folder = s3.first_file(list(SAM3_RUNS), h, src, "sam.json")
            if folder is None:
                continue
            words = [
                f"{h} {pic} ({item['reading']}, {item['split']}): "
                f"before {'flagged' if vb else 'passes' if vb is not None else 'no outline'}, "
                f"after {'flagged' if va else 'passes' if va is not None else 'no outline'}",
                f"before ({b['candidate']}): {_m(cb.get('measures'))}",
                f"after ({a['candidate']}): {_m(ca.get('measures'))}",
            ]
            _draw_outlines(
                folder.parent,
                pictures[h]["roof"],
                {"before": cb.get("outline"), "after": ca.get("outline")},
                words,
                Path(args.out) / f"{pic}_{h}.jpg",
            )
    lc._write(Path(args.out) / "changes.json", {"changes": listed})
    print(json.dumps({"changes": len(listed)}))
    return 0


def _m(m: Mapping[str, float] | None) -> str:
    if not m:
        return "no outline"
    return f"draft outside {m['outside']:.0%}, building left out {m['missed']:.0%}"


def percand_stage(args: argparse.Namespace) -> int:
    """For the record, not the choice: each candidate's own development choice under the rule
    (with the second side and without), and the held-out houses at that choice. Read after
    ``heldout``; nothing here changes ``chosen.json``."""
    score = Path(args.score)
    if not (score / "heldout.json").is_file():
        print("run heldout first: the choice is scored before the record", file=sys.stderr)
        return 2
    rows = lc._read(score / "rows.json")
    pictures = _pictures()
    dev = [h for h in rows if pictures[h]["split"] == "development"]
    held = [h for h in rows if pictures[h]["split"] == "held_out"]
    out: dict[str, Any] = {}
    for pic in PICTURES:
        for cand in CANDIDATES:
            for sided, misses in (("one", (None,)), ("two", MISSED_LINES)):
                best: tuple[tuple[Any, ...], float, float | None, dict[str, Any]] | None = None
                for out_line in OUTSIDE_LINES:
                    for miss_line in misses:
                        t = tally(rows, pictures, dev, pic, cand.id, out_line, miss_line)
                        if not t["n_fits"] or len(t["fits"]) / t["n_fits"] > NOISE_LIMIT:
                            continue
                        key = (
                            t["planted"][STRIP][0],
                            t["planted"][THIRD][0],
                            out_line,
                            math.inf if miss_line is None else miss_line,
                        )
                        if best is None or key > best[0]:
                            best = (key, out_line, miss_line, t)
                name = f"{pic}|{cand.id}|{sided}"
                if best is None:
                    out[name] = None
                    continue
                _, o, m, t = best
                hh = tally(rows, pictures, held, pic, cand.id, o, m)
                out[name] = {
                    "out_line": o,
                    "miss_line": m,
                    "dev_fits": [len(t["fits"]), t["n_fits"]],
                    "dev_strips": t["planted"][STRIP],
                    "dev_thirds": t["planted"][THIRD],
                    "held_wrong": hh["wrong"],
                    "held_n_wrong": hh["n_wrong"],
                    "held_fits": hh["fits"],
                    "held_n_fits": hh["n_fits"],
                    "held_strips": hh["planted"][STRIP],
                    "held_thirds": hh["planted"][THIRD],
                }
    joins: dict[str, Any] = {}
    for cand in CANDIDATES:
        if cand.merge.gap_m is None:
            continue
        n_pics = n_joined = n_looked = 0
        for row in rows.values():
            for e in row.values():
                c = e["candidates"][cand.id]
                looked = c.get("joined") or []
                if c.get("measures") is None:
                    continue
                n_pics += 1
                n_looked += len(looked)
                got = sum(1 for j in looked if j["joined"])
                n_joined += got
                joins.setdefault(cand.id, {"pictures_with_a_join": 0})
                joins[cand.id]["pictures_with_a_join"] += int(got > 0)
        joins.setdefault(cand.id, {"pictures_with_a_join": 0})
        joins[cand.id].update(
            {"pictures": n_pics, "instances_looked_at": n_looked, "instances_joined": n_joined}
        )
    lc._write(score / "percand.json", {"per_candidate": out, "joins": joins})
    print(json.dumps(joins, indent=1))
    return 0


# ------------------------------------------------------------------ founder pictures (free)


def founder_stage(args: argparse.Namespace) -> int:
    """Numbered steps for one house and picture: the picture, the draft, SAM 3's buildings,
    section 188's outline and its verdict, the fix's outline and its verdict."""
    from PIL import Image, ImageDraw

    score = Path(args.score)
    rows = lc._read(score / "rows.json")
    pictures = _pictures()
    h, pic = args.house.split("/")
    src = "google" if pic == "google" else "public"
    sam = s3.first_file(list(SAM3_RUNS), h, src, "sam.json")
    assert sam is not None
    doc = lc._read(sam)
    roof = pictures[h]["roof"]
    e = rows[h][src]
    before = e["candidates"][args.before]
    after = e["candidates"][args.after]
    out = Path(args.out) / f"{h}_{pic}"
    out.mkdir(parents=True, exist_ok=True)
    with Image.open(sam.parent / "sent.jpg") as im:
        base = im.convert("RGB")
    scale = max(1, math.ceil(900 / base.width))
    base = base.resize((base.width * scale, base.height * scale), Image.Resampling.LANCZOS)
    w = max(3, base.width // 250)

    def px(ring: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
        return [(x * scale, y * scale) for x, y in s3.to_sent_px(doc, ring)]

    def caption(img: Any, lines: Sequence[str], name: str) -> None:
        band = 22 * len(lines) + 12
        c = Image.new("RGB", (img.width, img.height + band), (255, 255, 255))
        c.paste(img, (0, 0))
        dd = ImageDraw.Draw(c)
        for i, t in enumerate(lines):
            dd.text((10, img.height + 6 + 22 * i), t, fill=(0, 0, 0), font_size=17)
        c.save(out / name, quality=90)

    def ring(img: Any, r: Sequence[Sequence[float]] | None, colour: Any, width: int) -> None:
        if r:
            p = px(r)
            ImageDraw.Draw(img).line([*p, p[0]], fill=colour, width=width)

    where = "Google's straight-down view" if src == "google" else "the public aerial photo"
    caption(
        base.copy(),
        [
            f"1. {h}: {where}, 80 m round the pin.",
            f"   What a person reading it found: the lidar draft {pictures[h]['reading']}.",
        ],
        "1_picture.jpg",
    )
    img = base.copy()
    ring(img, roof, s3.COLOURS["draft"], w)
    caption(
        img, ["2. The lidar roof draft (red): what Basis would price the roof from."], "2_draft.jpg"
    )
    img = base.copy()
    for _, m in s3.instances_of(doc, s3.Candidate("b", ("building",), 0.5, "")):
        mm = Image.fromarray((np.asarray(m, dtype=bool) * 90).astype("uint8")).resize(
            img.size, Image.Resampling.NEAREST
        )
        tint = Image.new("RGBA", img.size, (255, 220, 0, 0))
        tint.putalpha(mm)
        img = Image.alpha_composite(img.convert("RGBA"), tint).convert("RGB")
    caption(
        img,
        ['3. SAM 3 asked for "building": each building it found is tinted yellow.'],
        "3_sam3.jpg",
    )
    bl, al = args.before_lines.split(","), args.after_lines.split(",")
    b_out, b_miss = float(bl[0]), (None if bl[1] == "none" else float(bl[1]))
    a_out, a_miss = float(al[0]), (None if al[1] == "none" else float(al[1]))
    img = base.copy()
    ring(img, before.get("outline"), (255, 220, 0), w)
    ring(img, roof, s3.COLOURS["draft"], max(2, w // 2))
    vb = flagged(before.get("measures"), b_out, b_miss)
    caption(
        img,
        [
            "4. Before (section 188): only the building at the pin (yellow), one side measured.",
            f"   {_m(before.get('measures'))}.",
            f"   Verdict at {b_out:.0%} outside: "
            + ("flagged" if vb else "passes" if vb is not None else "not checked (no outline)"),
        ],
        "4_before.jpg",
    )
    img = base.copy()
    ring(img, after.get("outline"), (0, 255, 120), w)
    ring(img, roof, s3.COLOURS["draft"], max(2, w // 2))
    va = flagged(after.get("measures"), a_out, a_miss)
    joined_n = len([j for j in after.get("joined") or [] if j["joined"]])
    lines = [
        f"5. After: {joined_n} touching instance(s) joined to the house (green); "
        "both sides measured.",
        f"   {_m(after.get('measures'))}.",
        f"   Verdict at {a_out:.0%} outside"
        + (f" or {a_miss:.0%} left out" if a_miss is not None else "")
        + ": "
        + ("flagged" if va else "passes" if va is not None else "not checked (no outline)"),
    ]
    caption(img, lines, "5_after.jpg")
    lc._write(
        out / "numbers.json",
        {
            "house": h,
            "picture": pic,
            "before": {"candidate": args.before, "measures": before.get("measures"), "flagged": vb},
            "after": {
                "candidate": args.after,
                "measures": after.get("measures"),
                "flagged": va,
                "joined": after.get("joined"),
            },
        },
    )
    print(json.dumps({"house": h, "before": vb, "after": va}))
    return 0


# ------------------------------------------------------------------ cli


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="evals.overhead_sam3_two_sided")
    sub = p.add_subparsers(dest="stage", required=True)
    s = sub.add_parser("score")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--houses", default="all")
    c = sub.add_parser("choose")
    c.add_argument("--score", required=True)
    hd = sub.add_parser("heldout")
    hd.add_argument("--score", required=True)
    ch = sub.add_parser("changes")
    ch.add_argument("--score", required=True)
    ch.add_argument("--out", required=True)
    pc = sub.add_parser("percand")
    pc.add_argument("--score", required=True)
    fo = sub.add_parser("founder")
    fo.add_argument("--score", required=True)
    fo.add_argument("--out", required=True)
    fo.add_argument("--house", required=True)
    fo.add_argument("--before", default="building")
    fo.add_argument("--after", required=True)
    fo.add_argument("--before-lines", default="0.3,none")
    fo.add_argument("--after-lines", required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    stage = {
        "score": score_stage,
        "choose": choose_stage,
        "heldout": heldout_stage,
        "changes": changes_stage,
        "percand": percand_stage,
        "founder": founder_stage,
    }[args.stage]
    return stage(args)


if __name__ == "__main__":
    sys.exit(main())


__all__ = [
    "CANDIDATES",
    "MISSED_LINES",
    "Merge",
    "choose",
    "flagged",
    "joined",
    "others_beside",
    "outline_joined",
    "tally",
]
