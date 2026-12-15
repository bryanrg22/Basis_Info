"""``python -m evals.footprint_keep``: the lidar roof kept to the building footprint on record
(EVAL_REPORT 154).

The size check (EVAL_REPORT 133) refuses a drafted roof under half or over twice the footprint
on record, and cannot see a roof joined to a tree or a neighbour below twice it. The footprint
can do more than be compared: it can say which points may be this building's
(:func:`basis.geo.shell.derive`'s ``keep_to``). This harness measures that on three sets of
buildings, every candidate beside today's shell:

* ``fairfax``: a county's houses, each with the county's own roof outline (the truth) and the
  footprint on record (USA Structures, another source): how far the footprint sits from the
  truth, how well each way of moving it onto the lidar's roof finds that, and each candidate's
  outline against the truth.
* ``habs``: the measured houses standing unchanged: the walls, gutter and wall height a
  candidate hands a study, against the drawings.
* ``coverage``: a coverage run's houses (:mod:`evals.lidar_coverage`) with the footprints a
  setups run stored: what each rule re-reads, what a reader had made of the draft it replaces,
  and the drafted roof against the footprint before and after.

A candidate is a margin (how far outside the footprint a point may be) and a way of moving the
footprint (not at all, by the outlines' edges, by overlap). A rule is a candidate and when it
is used: always, or only where the first roof is more than so many times the footprint.
``sweep`` reads every house once under today's
shell and every candidate; ``report`` scores the rules from those reads, as
:func:`basis.geo.shell.derive_kept` applies them (the tests hold the two equal); ``product``
runs the product's own drafts (:func:`evals.lidar_setups.score`) with the rule off and on.

Free: cached public points and one public footprint request a house (``fetch``); no model.
The houses are private homes: every file goes under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.footprint_keep fetch --out DIR
    uv run python -m evals.footprint_keep sweep --out DIR --from RUN --structures FILE
    uv run python -m evals.footprint_keep report --out DIR --readings FILE ...
    uv run python -m evals.footprint_keep product --out DIR --from RUN --structures FILE
    uv run python -m evals.footprint_keep pictures --out DIR --from RUN --houses h020,h179
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.geo import shell
from basis.geo.http import PoliteClient
from evals import lidar_coverage as lc
from evals import lidar_setups as ls
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import outline_shape as osh
from evals import record
from evals import site_truth as st

COMPONENT: Final = "footprint_keep"
VERSION: Final = "v1"
#: ``shell.derive``'s keywords under the product's settings today.
PRODUCT: Final[dict[str, Any]] = {"pieces": "one", "old_classes": "read", "wall_planes": "drop"}
TODAY: Final = "today"
MARGINS_M: Final = (1.0, shell.KEEP_MARGIN_M, 3.0)
ALIGNS: Final[tuple[shell.KeepAlign, ...]] = ("off", "edges", "overlap", "clear")
#: The first roof is read again when it is over this many times the footprint.
OVERS: Final = (1.25, 1.33, shell.KEEP_OVER, 1.67, 2.0)
#: The size check's range (EVAL_REPORT 133).
AGREES: Final = (0.5, 2.0)
SETS: Final = ("fairfax", "habs", "coverage")
#: How far a footprint is looked for from where it is drawn, when measuring its true offset.
OFFSET_REACH_M: Final = 8.0
Ring = list[tuple[float, float]]


def candidate_name(margin_m: float, align: str) -> str:
    return (
        f"margin {margin_m:g} m, moved by {align}" if align != "off" else f"margin {margin_m:g} m"
    )


CANDIDATES: Final = tuple((m, a) for a in ALIGNS for m in MARGINS_M)
BUILT: Final = candidate_name(shell.KEEP_MARGIN_M, shell.KEEP_ALIGN)


# ------------------------------------------------------------------ one house


def describe(s: shell.Shell) -> dict[str, Any]:
    """What a read of a house leaves for the tables: the roof ring, its area, the quantities a
    study would be handed, and how the footprint was moved."""
    ring = [[round(x, 3), round(y, 3)] for x, y in s.roof_outline_m]
    return {
        "code": s.code,
        "found": s.roof_plan_m2 is not None,
        "ring": ring,
        "ring_m2": shell.ring_area(s.roof_outline_m) if len(ring) >= 3 else None,
        "roof_plan_m2": s.roof_plan_m2,
        "roof_area_m2": s.roof_area_m2,
        "perimeter_m": s.perimeter_m,
        "long_side_m": s.long_side_m,
        "wall_face_m2": s.wall_face_m2,
        "gutter_m": s.gutter_m,
        "eave_main_m": s.eave_main_m,
        "reaches_edge": s.reaches_box_edge,
        "kept": s.kept_to_footprint,
        "moved_m": list(s.footprint_moved_m),
    }


def read_house(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    footprint: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Today's shell and, with a usable footprint, every candidate's (:data:`CANDIDATES`)."""
    started = time.perf_counter()
    out: dict[str, Any] = {TODAY: describe(shell.derive(points, lon, lat, box, **PRODUCT))}
    out[TODAY]["seconds"] = round(time.perf_counter() - started, 3)
    usable = shell._footprint_ring(footprint)
    if usable is None:
        return out
    ring, _ = usable
    for margin, align in CANDIDATES:
        started = time.perf_counter()
        got = shell.derive(
            points,
            lon,
            lat,
            box,
            **PRODUCT,
            keep_to=ring,
            keep_margin_m=margin,
            keep_align=align,
        )
        row = describe(got)
        row["seconds"] = round(time.perf_counter() - started, 3)
        out[candidate_name(margin, align)] = row
    return out


def ratio(row: Mapping[str, Any], footprint_m2: float | None) -> float | None:
    """The roof's outline over the footprint's area, as the size check divides them."""
    area = row.get("ring_m2") or row.get("roof_plan_m2")
    if not area or not footprint_m2:
        return None
    return float(area) / float(footprint_m2)


def choose(
    reads: Mapping[str, Mapping[str, Any]],
    footprint_m2: float | None,
    *,
    candidate: str,
    over: float | None,
) -> tuple[str, str | None]:
    """Which read a rule hands on, and why the second was made (``None``: it was not), as
    :func:`basis.geo.shell.derive_kept` decides. ``over=None`` is the rule "always"."""
    first = reads[TODAY]
    kept = reads.get(candidate)
    if kept is None:
        return TODAY, None
    r = ratio(first, footprint_m2)
    why: str | None = None
    if over is None:
        why = "always"
    elif r is not None and r > over:
        why = "larger"
    if why is None or not kept.get("found") or not kept.get("kept"):
        return TODAY, None
    return candidate, why


# ------------------------------------------------------------------ truths


def ring_cells(ring: Sequence[Sequence[float]], west: float, south: float, n: int) -> NDArray[Any]:
    """The 0.5 m cells whose centre is inside a ring in metres, on an ``n`` by ``n`` grid."""
    xs = west + (np.arange(n) + 0.5) * shell.CELL_M
    ys = south + (np.arange(n) + 0.5) * shell.CELL_M
    gx, gy = np.meshgrid(xs, ys, indexing="ij")
    hit = shell.points_in_ring(
        np.column_stack([gx.ravel(), gy.ravel()]), np.asarray(ring, dtype=np.float64)
    )
    return np.asarray(hit.reshape(n, n))


def true_offset(footprint: Sequence[Sequence[float]], truth: Sequence[Sequence[float]]) -> Ring:
    """The move east and north (metres, to the 0.5 m cell) that lays a footprint best over the
    true outline: the most cells in common, the shortest of equal moves. Returned as one pair
    in a list with the overlap before and after: ``[(east, north), (iou_before, iou_after)]``."""
    both = np.asarray([*footprint, *truth], dtype=np.float64)
    pad = OFFSET_REACH_M + 2.0
    west, south = float(both[:, 0].min() - pad), float(both[:, 1].min() - pad)
    span = max(float(both[:, 0].max()) - west, float(both[:, 1].max()) - south) + pad
    n = int(np.ceil(span / shell.CELL_M))
    a, b = ring_cells(footprint, west, south, n), ring_cells(truth, west, south, n)
    reach = int(round(OFFSET_REACH_M / shell.CELL_M))
    best: tuple[int, int, int, int] | None = None
    for di in range(-reach, reach + 1):
        for dj in range(-reach, reach + 1):
            score = (int((shell.shift_cells(a, di, dj) & b).sum()), -(di * di + dj * dj), di, dj)
            if best is None or score > best:
                best = score
    assert best is not None
    _, _, di, dj = best

    def iou(x: NDArray[Any]) -> float:
        union = int((x | b).sum())
        return float((x & b).sum()) / union if union else 0.0

    return [
        (di * shell.CELL_M, dj * shell.CELL_M),
        (iou(a), iou(shell.shift_cells(a, di, dj))),
    ]


def against_truth(row: Mapping[str, Any], truth: Ring) -> dict[str, float] | None:
    ring = [(float(x), float(y)) for x, y in row.get("ring") or []]
    if len(ring) < 3 or len(truth) < 3:
        return None
    got = oe.shape_metrics(ring, truth)
    return {k: round(float(got[k]), 4) for k in ("iou", "area_pct", "perimeter_pct", "dist_mean_m")}


def against_drawings(row: Mapping[str, Any], truths: Mapping[str, float]) -> dict[str, float]:
    """Signed percent errors of the quantities a study is handed, against the drawings."""
    out: dict[str, float] = {}
    values = {**row, "roof_plan_drawn_m2": row.get("ring_m2")}
    for key, (truth_key, factor) in osh.HABS_PAIRS.items():
        got, truth = values.get(key), truths.get(truth_key)
        if got is not None and truth:
            out[key] = round((float(got) * factor - truth) / truth * 100.0, 2)
    return out


# ------------------------------------------------------------------ the sets


def houses_of(args: argparse.Namespace, which: str) -> Iterator[osh.House]:
    if which == "fairfax":
        yield from osh.fairfax_houses(args.fairfax, args.fairfax_truth)
    elif which == "habs":
        yield from osh.habs_houses(args.habs, args.habs_truth)
    elif args.source is not None:
        yield from osh.coverage_houses(args.source)


def load_structures(args: argparse.Namespace, which: str) -> dict[str, Any]:
    path = args.structures if which == "coverage" else args.out / f"structures_{which}.json"
    if path is None or not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    return dict(doc.get("houses", doc)) if isinstance(doc, dict) else {}


async def run_fetch(args: argparse.Namespace) -> int:
    """The footprint on record at each county and measured house's pin, kept in the run."""
    args.out.mkdir(parents=True, exist_ok=True)
    client = PoliteClient(host_interval_s=1.0)
    try:
        for which in ("fairfax", "habs"):
            path = args.out / f"structures_{which}.json"
            have = load_structures(args, which)
            pins = {h.id: (h.lon, h.lat) for h in houses_of(args, which) if h.id not in have}
            have.update(await ls.fetch_structures(client, pins))
            path.write_text(json.dumps(have, indent=1) + "\n", encoding="utf-8")
            print(f"{which}: {sum(1 for v in have.values() if v)} footprints of {len(have)}")
    finally:
        await client.aclose()
    return 0


def run_sweep(args: argparse.Namespace) -> int:
    k, n = (int(v) for v in args.part.split("/")) if args.part else (1, 1)
    for which in args.sets.split(","):
        structures = load_structures(args, which)
        folder = args.out / "sweep" / which
        folder.mkdir(parents=True, exist_ok=True)
        for index, h in enumerate(houses_of(args, which)):
            target = folder / f"{h.id}.json"
            if index % n != k - 1 or target.is_file():
                continue
            footprint = structures.get(h.id)
            doc: dict[str, Any] = {
                "id": h.id,
                "footprint_m2": (footprint or {}).get("area_m2"),
                "reads": read_house(h.points, h.lon, h.lat, h.box, footprint),
            }
            usable = shell._footprint_ring(footprint)
            if usable is not None:
                doc["footprint_ring"] = [
                    [round(x, 3), round(y, 3)] for x, y in oe.local_ring(usable[0], h.lon, h.lat)
                ]
            if which == "fairfax":
                truth = [(float(x), float(y)) for x, y in h.reference]
                doc["truth_ring"] = [[round(x, 3), round(y, 3)] for x, y in truth]
                doc["truth_m2"] = shell.ring_area(truth)
                if "footprint_ring" in doc:
                    (east, north), (before, after) = true_offset(doc["footprint_ring"], truth)
                    doc["true_offset_m"] = [east, north]
                    doc["footprint_iou"] = [round(before, 4), round(after, 4)]
                for row in doc["reads"].values():
                    row["truth"] = against_truth(row, truth)
            elif which == "habs":
                doc["truths"] = dict(h.truths)
                for row in doc["reads"].values():
                    row["drawings"] = against_drawings(row, h.truths)
            target.write_text(json.dumps(doc) + "\n", encoding="utf-8")
            print(f"{which} {h.id}: {len(doc['reads'])} reads", flush=True)
    return 0


def load_sweep(out: Path, which: str) -> dict[str, dict[str, Any]]:
    folder = out / "sweep" / which
    if not folder.is_dir():
        return {}
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))
    }


# ------------------------------------------------------------------ the tables


def rules() -> list[tuple[str, str, float | None]]:
    """Every rule scored: (its name, the candidate, the ratio it re-reads over or None)."""
    out: list[tuple[str, str, float | None]] = []
    for margin, align in CANDIDATES:
        name = candidate_name(margin, align)
        out.append((f"always: {name}", name, None))
        out.extend((f"over {over:g} times: {name}", name, over) for over in OVERS)
    return out


def _mean(values: Sequence[float]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


def offsets_table(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """How far the footprint on record sits from the county's outline, and how far from that
    each way of moving it lands (the vector difference, metres)."""
    rows = [h for h in houses.values() if "true_offset_m" in h]
    size = [float(np.hypot(*h["true_offset_m"])) for h in rows]
    out: dict[str, Any] = {
        "houses": len(rows),
        "offset_m": lc._spread(size),
        "over_1_m": sum(1 for v in size if v > 1.0),
        "over_2_m": sum(1 for v in size if v > 2.0),
        "over_3_m": sum(1 for v in size if v > 3.0),
        "iou_as_drawn": _mean([h["footprint_iou"][0] for h in rows]),
        "iou_moved_by_truth": _mean([h["footprint_iou"][1] for h in rows]),
        "left_by": {},
    }
    for align in ALIGNS:
        left: list[float] = []
        for h in rows:
            read = h["reads"].get(candidate_name(shell.KEEP_MARGIN_M, align))
            if read is None or not read.get("kept"):
                continue
            moved = read["moved_m"]
            left.append(
                float(np.hypot(moved[0] - h["true_offset_m"][0], moved[1] - h["true_offset_m"][1]))
            )
        out["left_by"][align] = {
            "houses": len(left),
            "left_m": lc._spread(left),
            "within_1_m": sum(1 for v in left if v <= 1.0),
            "within_2_m": sum(1 for v in left if v <= 2.0),
        }
    return out


def truth_table(houses: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each rule's outline against the county's, on every house both today's shell and the
    rule draw; and on the houses the rule changes, how many it moves nearer the truth."""
    out: list[dict[str, Any]] = []
    for name, candidate, over in [(TODAY, TODAY, None), *rules()]:
        scored: list[Mapping[str, float]] = []
        base: list[Mapping[str, float]] = []
        changed = nearer = farther = 0
        for h in houses.values():
            first = h["reads"][TODAY].get("truth")
            pick, why = (
                (TODAY, None)
                if name == TODAY
                else choose(h["reads"], h.get("footprint_m2"), candidate=candidate, over=over)
            )
            got = h["reads"][pick].get("truth")
            if first is None or got is None:
                continue
            scored.append(got)
            base.append(first)
            if why is not None:
                changed += 1
                nearer += got["iou"] > first["iou"] + 0.005
                farther += got["iou"] < first["iou"] - 0.005
        out.append(
            {
                "rule": name,
                "houses": len(scored),
                "changed": changed,
                "nearer": nearer,
                "farther": farther,
                "iou": _mean([s["iou"] for s in scored]),
                "area_abs_pct": _mean([abs(s["area_pct"]) for s in scored]),
                "area_pct": _mean([s["area_pct"] for s in scored]),
                "perimeter_abs_pct": _mean([abs(s["perimeter_pct"]) for s in scored]),
                "worst_area_pct": max((abs(s["area_pct"]) for s in scored), default=None),
                "edge_m": _mean([s["dist_mean_m"] for s in scored]),
            }
        )
    return out


def drawings_table(houses: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each rule's quantities against the measured drawings (mean absolute percent)."""
    out: list[dict[str, Any]] = []
    for name, candidate, over in [(TODAY, TODAY, None), *rules()]:
        errors: dict[str, list[float]] = {k: [] for k in osh.HABS_PAIRS}
        changed = 0
        for h in houses.values():
            pick, why = (
                (TODAY, None)
                if name == TODAY
                else choose(h["reads"], h.get("footprint_m2"), candidate=candidate, over=over)
            )
            changed += why is not None
            for key, value in (h["reads"][pick].get("drawings") or {}).items():
                errors[key].append(abs(float(value)))
        out.append(
            {
                "rule": name,
                "houses": len(houses),
                "changed": changed,
                **{key: _mean(values) for key, values in errors.items()},
                **{f"{key}_n": len(values) for key, values in errors.items()},
            }
        )
    return out


def band(r: float | None) -> str:
    if r is None:
        return "no roof"
    if r < AGREES[0]:
        return "under half"
    if r > AGREES[1]:
        return "over twice"
    return "inside"


def coverage_table(
    houses: Mapping[str, Mapping[str, Any]], readings: Mapping[str, str] | None
) -> list[dict[str, Any]]:
    """Each rule on a coverage run's houses: how many it re-reads and why, what a reader had
    made of the drafts it replaces, and where the roof stands against the footprint after."""
    out: list[dict[str, Any]] = []
    for name, candidate, over in [(TODAY, TODAY, None), *rules()]:
        why_count: Counter[str] = Counter()
        replaced: Counter[str] = Counter()
        after: Counter[str] = Counter()
        which: list[str] = []
        for hid, h in houses.items():
            area = h.get("footprint_m2")
            pick, why = (
                (TODAY, None)
                if name == TODAY
                else choose(h["reads"], area, candidate=candidate, over=over)
            )
            if h["reads"][TODAY].get("found"):
                after[band(ratio(h["reads"][pick], area)) if area else "no footprint"] += 1
            if why is not None:
                why_count[why] += 1
                which.append(hid)
                replaced[(readings or {}).get(hid, "unread")] += 1
        out.append(
            {
                "rule": name,
                "reread": sum(why_count.values()),
                "why": dict(why_count),
                "replaced": dict(replaced),
                "after": dict(after),
                "houses": which,
            }
        )
    return out


def changes(
    houses: Mapping[str, Mapping[str, Any]],
    readings: Mapping[str, str] | None,
    *,
    candidate: str = BUILT,
    over: float = shell.KEEP_OVER,
) -> list[dict[str, Any]]:
    """House by house, what the built rule replaces: for the pictures and the reader."""
    out: list[dict[str, Any]] = []
    for hid, h in houses.items():
        area = h.get("footprint_m2")
        pick, why = choose(h["reads"], area, candidate=candidate, over=over)
        if why is None:
            continue
        first, kept = h["reads"][TODAY], h["reads"][pick]
        before, now = ratio(first, area), ratio(kept, area)
        out.append(
            {
                "house": hid,
                "why": why,
                "read_before": (readings or {}).get(hid, "unread"),
                "ratio_before": None if before is None else round(before, 2),
                "ratio_after": None if now is None else round(now, 2),
                "code_before": first.get("code"),
                "code_after": kept.get("code"),
                "moved_m": kept.get("moved_m"),
            }
        )
    return out


# ------------------------------------------------------------------ the report


def _f(value: Any, digits: int = 1) -> str:
    return "" if value is None else f"{value:.{digits}f}"


def _spread_text(s: Mapping[str, Any] | None) -> str:
    if not s:
        return ""
    return f"{s['median']:.1f} (p90 {s['p90']:.1f}, most {s['worst']:.1f})"


def markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        "# The lidar roof kept to the footprint on record (EVAL_REPORT 154)",
        "",
        f"Built rule: read again where the roof is over {shell.KEEP_OVER:g} times the footprint, "
        f"{BUILT}.",
        "",
    ]
    off = doc.get("offsets")
    if off:
        lines += [
            "## The footprint on record against the county's outline",
            "",
            f"{off['houses']} houses. The move that lays the footprint best over the county's "
            f"outline, metres: {_spread_text(off['offset_m'])}; over 1 m on {off['over_1_m']}, "
            f"over 2 m on {off['over_2_m']}, over 3 m on {off['over_3_m']}. Overlap as drawn "
            f"{_f(off['iou_as_drawn'], 2)}, moved so {_f(off['iou_moved_by_truth'], 2)}.",
            "",
            "| Moved by | Houses | Left from the true place, m | Within 1 m | Within 2 m |",
            "|---|---|---|---|---|",
        ]
        for align, row in off["left_by"].items():
            lines.append(
                f"| {align} | {row['houses']} | {_spread_text(row['left_m'])} | "
                f"{row['within_1_m']} | {row['within_2_m']} |"
            )
        lines.append("")
    if doc.get("fairfax"):
        lines += [
            "## Each rule's outline against the county's",
            "",
            "| Rule | Houses | Re-read | Nearer / farther | Overlap | Area, mean abs % | "
            "Area, mean % | Worst area % | Perimeter, mean abs % | Edge apart, m |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for r in doc["fairfax"]:
            lines.append(
                f"| {r['rule']} | {r['houses']} | {r['changed']} | {r['nearer']} / "
                f"{r['farther']} | {_f(r['iou'], 3)} | {_f(r['area_abs_pct'])} | "
                f"{_f(r['area_pct'])} | {_f(r['worst_area_pct'])} | "
                f"{_f(r['perimeter_abs_pct'])} | {_f(r['edge_m'], 2)} |"
            )
        lines.append("")
    if doc.get("habs"):
        keys = list(osh.HABS_PAIRS)
        lines += [
            "## Each rule against the measured drawings (mean absolute %, houses)",
            "",
            "| Rule | Re-read | " + " | ".join(keys) + " |",
            "|---|---|" + "---|" * len(keys),
        ]
        for r in doc["habs"]:
            cells = " | ".join(f"{_f(r[k])} ({r[k + '_n']})" for k in keys)
            lines.append(f"| {r['rule']} | {r['changed']} | {cells} |")
        lines.append("")
    if doc.get("coverage"):
        lines += [
            "## Each rule on the coverage run's houses",
            "",
            "| Rule | Re-read | Of those, read before as wrong / fits / "
            "unclear / unread | Roofs after: inside the size check / over twice / under half |",
            "|---|---|---|---|",
        ]
        for r in doc["coverage"]:
            rep, aft = r["replaced"], r["after"]
            lines.append(
                f"| {r['rule']} | {r['reread']} | {rep.get('wrong', 0)} / {rep.get('fits', 0)} / "
                f"{rep.get('unclear', 0)} / {rep.get('unread', 0)} | {aft.get('inside', 0)} / "
                f"{aft.get('over twice', 0)} / {aft.get('under half', 0)} |"
            )
        lines.append("")
    if doc.get("changes"):
        lines += [
            "## What the built rule replaces, house by house",
            "",
            "| House | Why | Read before | Roof over footprint before | After | Moved, m |",
            "|---|---|---|---|---|---|",
        ]
        for c in doc["changes"]:
            moved = c.get("moved_m") or [0, 0]
            lines.append(
                f"| {c['house']} | {c['why']} | {c['read_before']} | {_f(c['ratio_before'], 2)} "
                f"| {_f(c['ratio_after'], 2)} | {moved[0]:+.1f} east, {moved[1]:+.1f} north |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    readings = ls.load_readings(args.readings or [])
    sets = {which: load_sweep(args.out, which) for which in SETS}
    doc: dict[str, Any] = {
        "product": PRODUCT,
        "built": {"candidate": BUILT, "over": shell.KEEP_OVER},
        "houses": {which: len(found) for which, found in sets.items()},
    }
    if sets["fairfax"]:
        doc["offsets"] = offsets_table(sets["fairfax"])
        doc["fairfax"] = truth_table(sets["fairfax"])
    if sets["habs"]:
        doc["habs"] = drawings_table(sets["habs"])
    if sets["coverage"]:
        doc["coverage"] = coverage_table(sets["coverage"], readings)
        doc["changes"] = changes(sets["coverage"], readings)
    seconds = [
        row["seconds"]
        for found in sets.values()
        for h in found.values()
        for name, row in h["reads"].items()
        if name == BUILT
    ]
    doc["seconds_a_read"] = lc._spread(seconds)
    for which, found in sets.items():
        for hid in found:
            rec.case(f"{which}/{hid}", "passed")
    (args.out / "footprint_keep.json").write_text(json.dumps(doc, indent=1) + "\n", "utf-8")
    (args.out / "footprint_keep.md").write_text(markdown(doc), encoding="utf-8")
    print(f"{doc['houses']}: {args.out / 'footprint_keep.md'}")
    rec.finish(doc["houses"])
    return 0


# ------------------------------------------------------------------ the product's drafts


def product_setups() -> list[ls.Setup]:
    """The product's settings today, and the same with the roof kept to the footprint."""
    base = ls.SETUPS["wall planes"]
    return [
        replace(base, name="size check only", what=base.what),
        replace(
            base,
            name="kept to the footprint",
            what=base.what + ", and GEO_SHELL_KEEP larger (section 154)",
            keep="larger",
        ),
    ]


def run_product(args: argparse.Namespace) -> int:
    structures = load_structures(args, "coverage")
    k, n = (int(v) for v in args.part.split("/")) if args.part else (1, 1)
    folder = args.out / "product"
    folder.mkdir(parents=True, exist_ok=True)
    for index, h in enumerate(osh.coverage_houses(args.source)):
        target = folder / f"{h.id}.json"
        if index % n != k - 1 or target.is_file():
            continue
        meta = json.loads((args.source / "houses" / h.id / "points.json").read_text("utf-8"))
        rows = ls.score(
            h.points,
            (h.lon, h.lat),
            meta["box_lonlat"],
            product_setups(),
            project=meta.get("project"),
            structure=structures.get(h.id),
        )
        target.write_text(json.dumps(rows, default=str) + "\n", encoding="utf-8")
        print(h.id, {name: row["outcome"] for name, row in rows.items()}, flush=True)
    return 0


# ------------------------------------------------------------------ pictures


PICTURE_PX: Final = 760
PICTURE_PAD_M: Final = 8.0


def picture(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    doc: Mapping[str, Any],
    candidate: str,
    second: str = "",
) -> Any:
    """One house as a picture: the points more than 1.5 m above the ground, green low and
    orange high; the footprint on record in yellow, today's roof in magenta, the roof kept
    to the footprint in cyan, the pin a red cross. With a ``second`` candidate, its roof is
    white and the footprint as it moved it thin yellow; without one, the county's outline
    (where there is one) is white. North is up; the bar is 10 m."""
    from PIL import Image, ImageDraw

    from basis.geo.geometry import to_mercator

    k = float(np.cos(np.radians(lat)))
    cx, cy = to_mercator(lon, lat)
    east, north = (points.x - cx) * k, (points.y - cy) * k
    is_ground = points.cls == 2
    ground = float(np.median(points.z[is_ground])) if is_ground.any() else float(points.z.min())
    kept = doc["reads"].get(candidate)
    other = doc["reads"].get(second) if second else None
    foot = doc.get("footprint_ring") or []
    rings = [
        doc["reads"][TODAY]["ring"],
        foot,
        (kept or {}).get("ring") or [],
        (other or {}).get("ring") or [],
    ]
    flat = np.asarray([p for ring in rings for p in ring] or [[0.0, 0.0]], dtype=np.float64)
    x0, x1 = float(flat[:, 0].min()) - PICTURE_PAD_M, float(flat[:, 0].max()) + PICTURE_PAD_M
    y0, y1 = float(flat[:, 1].min()) - PICTURE_PAD_M, float(flat[:, 1].max()) + PICTURE_PAD_M
    scale = PICTURE_PX / max(x1 - x0, y1 - y0)
    w, h = int((x1 - x0) * scale) + 1, int((y1 - y0) * scale) + 1
    shade = np.zeros((h, w), dtype=np.float64)
    tall = (points.z - ground > 1.5) & (east > x0) & (east < x1) & (north > y0) & (north < y1)
    px = ((east[tall] - x0) * scale).astype(np.int64)
    py = ((y1 - north[tall]) * scale).astype(np.int64)
    height = np.clip((points.z[tall] - ground) / 10.0, 0.0, 1.0)
    for dy in (-1, 0, 1):  # a point is drawn three pixels wide
        for dx in (-1, 0, 1):
            np.maximum.at(
                shade,
                (np.clip(py + dy, 0, h - 1), np.clip(px + dx, 0, w - 1)),
                0.35 + 0.65 * height,
            )
    # Low points green, high points orange: a roof reads as one even tone, a tree as speckle.
    lit = shade > 0
    level = np.where(lit, (shade - 0.35) / 0.65, 0.0)
    red = np.where(lit, 60 + 195 * level, 0).astype(np.uint8)
    green = np.where(lit, 200 - 60 * level, 0).astype(np.uint8)
    blue = np.where(lit, 90 - 60 * level, 0).astype(np.uint8)
    image = Image.fromarray(np.stack([red, green, blue], axis=-1), "RGB")
    pen = ImageDraw.Draw(image)

    def line(ring: Sequence[Sequence[float]], colour: str, width: int) -> None:
        if len(ring) >= 3:
            at = [((x - x0) * scale, (y1 - y) * scale) for x, y in [*ring, ring[0]]]
            pen.line(at, fill=colour, width=width)

    line(foot, "yellow", 3)
    moved = other if second else kept
    if moved and any(moved.get("moved_m") or [0]):
        de, dn = moved["moved_m"]
        line([(x + de, y + dn) for x, y in foot], "yellow", 1)
    if not second:
        line(doc.get("truth_ring") or [], "white", 2)
    line(doc["reads"][TODAY]["ring"], "magenta", 3)
    if kept:
        line(kept["ring"], "cyan", 3)
    if other:
        line(other["ring"], "white", 2)
    ox, oy = (0 - x0) * scale, (y1 - 0) * scale
    pen.line([(ox - 9, oy), (ox + 9, oy)], fill="red", width=3)
    pen.line([(ox, oy - 9), (ox, oy + 9)], fill="red", width=3)
    pen.line([(12, h - 14), (12 + 10 * scale, h - 14)], fill="white", width=4)
    legend = f"{doc['id']}: yellow footprint, magenta today, cyan kept"
    pen.text((12, 8), legend + (", white kept after a move" if second else ""), fill="white")
    return image


def run_pictures(args: argparse.Namespace) -> int:
    names = [n for n in args.houses.split(",") if n]
    first, _, second = (args.candidate or BUILT).partition(";")
    out = args.out / ("pictures_two" if second else "pictures")
    out.mkdir(parents=True, exist_ok=True)
    sweep = load_sweep(args.out, args.set)
    for h in houses_of(args, args.set):
        if h.id in names and h.id in sweep:
            image = picture(h.points, h.lon, h.lat, sweep[h.id], first, second)
            image.save(out / f"{h.id}.png")
            print(out / f"{h.id}.png")
    return 0


# ------------------------------------------------------------------ the command line


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", str(Path.home() / "basis-eval-data")))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("stage", choices=("fetch", "sweep", "report", "product", "pictures"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--from", dest="source", type=Path, default=None, help="a coverage run")
    parser.add_argument("--structures", type=Path, default=None, help="its footprints on record")
    parser.add_argument("--fairfax", type=Path, default=data / "site_truth" / "lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    parser.add_argument("--habs", type=Path, default=data / "measure_truth" / "geo")
    parser.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    parser.add_argument("--sets", default=",".join(SETS))
    parser.add_argument("--set", default="coverage", choices=SETS, help="pictures: which set")
    parser.add_argument("--part", default="", help="k/n: every n-th house from the k-th")
    parser.add_argument("--houses", default="", help="pictures: names, comma separated")
    parser.add_argument(
        "--candidate", default="", help="pictures: the candidate drawn; two with ; between"
    )
    parser.add_argument("--readings", type=Path, action="append", help="a reader's readings")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "fetch":
        return asyncio.run(run_fetch(args))
    if args.stage == "sweep":
        return run_sweep(args)
    if args.stage == "report":
        return run_report(args)
    if args.stage == "product":
        return run_product(args)
    return run_pictures(args)


if __name__ == "__main__":
    sys.exit(main())
