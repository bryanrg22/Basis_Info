"""``python -m evals.rough_roofs``: a second read with a looser flatness limit where the
lidar shell found no building (EVAL_REPORT 209, ``GEO_SHELL_ROUGH_ROOFS``).

**The question.** Where a lidar project has no building class the shell classifies the roof
itself: single returns, 2 m or more above the ground, whose neighbours lie within 0.10 m of a
plane (``lasclassify``'s default). Section 130 found clear roofs that fail that test and left
the reason unverified. On such a house the shell says "no building at the pin" and the roof,
siding and gutter rows wait for the engineer. Does reading it once more with a looser limit
find the house, and does it start finding trees?

**Two stages**, both on stored points (no network, no paid call):

* ``houses``: every stored house as the product reads it today, and each house refused with
  ``GEO_SHELL_NO_BUILDING`` read again at each limit in :data:`LIMITS`, with the product's own
  size and shape checks against the footprint on record and the nine wall-height re-reads.
  A house that is drafted today is not read again (the product does not either); ``--same``
  reads every such house with the setting on and counts the records that differ (0 expected).
* ``controls``: the houses whose project *has* a building class, with the labels taken off
  (:func:`bare`: classes 3 to 6 become 1, as in a project that labels only ground). Two reads
  each with a known answer: the house itself (the labelled read is the truth for its roof),
  and up to :data:`TREE_PINS` spots dense in tall points the project did not label building,
  with no building point within :data:`TREE_CLEAR_M` (:func:`tree_pins`: trees, mostly),
  where any roof drafted is a wrong draft. The product reads again only where a footprint is
  on record, so each spot is given a made-up one (:func:`made_up_footprint`): the case of a
  house on record that the survey does not hold (built since, or gone), with trees there.

``report`` puts the stages into the tables of the section. Every file goes under the private
data directory (the houses are private homes); the section names them by label only.

Usage (from ``backEnd/``)::

    uv run python -m evals.rough_roofs houses --out RUN/houses --jobs 8
    uv run python -m evals.rough_roofs controls --out RUN/controls --jobs 8
    uv run python -m evals.rough_roofs report --runs RUN/houses RUN/controls --out RUN/report
"""

from __future__ import annotations

import argparse
import json
import math
import os
from collections.abc import Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import datum, lidar, shell
from basis.geo.geometry import from_mercator
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import measure_points, record

COMPONENT: Final = "rough_roofs"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
FAIRFAX: Final = DATA / "site_truth" / "lidar"

#: The limits compared; the product's is one of them.
LIMITS: Final = (0.12, shell.ROUGH_PLANAR_STD_M, 0.20)
#: The classes a project that labels only ground does not use: taken off for the controls.
LABELS: Final = (3, 4, 5, 6)
UNCLASSIFIED: Final = 1
#: A tree spot: a ``TREE_CELL_M`` cell holding ``TREE_POINTS`` or more points that stand
#: ``TREE_HEIGHT_M`` above the ground and are not building points (few projects label
#: vegetation, so the label is not asked for), no building point within ``TREE_CLEAR_M`` of
#: its centre (past the shell's own search distance, 15 m), ``TREE_EDGE_M`` inside the area
#: read; spots are ``TREE_APART_M`` apart. The area read is 80 m with the house in the
#: middle, so a spot is 20 m or more from the house and 15 m or more from the edge.
TREE_HEIGHT_M: Final = 3.0
TREE_CELL_M: Final = 10.0
TREE_POINTS: Final = 40
TREE_CLEAR_M: Final = 20.0
TREE_EDGE_M: Final = 15.0
TREE_APART_M: Final = 25.0
TREE_PINS: Final = 3
#: The made-up footprint at a tree spot: a square of this area, the middle of the stored
#: houses' footprints on record.
TREE_FOOTPRINT_M2: Final = 150.0


@dataclass(frozen=True, slots=True)
class Spec:
    """One stored house: where its points are and how the gather read them."""

    name: str
    points: Path
    pin: tuple[float, float]
    box_lonlat: tuple[float, float, float, float]
    shift: tuple[float, float]
    structure: Mapping[str, Any] | None


def specs() -> dict[str, Spec]:
    """The stored houses of section 130 and the Fairfax houses of section 128."""
    out: dict[str, Spec] = {}
    for name, h in sorted(dsc.load_houses().items()):
        box = h.lidar.get("box_lonlat")
        if h.points is None or not box:
            continue
        out[name] = Spec(name, h.points, h.pin, tuple(box), h.shift, h.structure)
    if FAIRFAX.is_dir():
        for sub in sorted(p for p in FAIRFAX.iterdir() if (p / "points.npz").is_file()):
            meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
            pin = (float(meta["pin"][0]), float(meta["pin"][1]))
            shift = datum.lidar_shift_m(pin[1], pin[0])
            out[sub.name] = Spec(sub.name, sub, pin, tuple(meta["box_lonlat"]), shift, None)
    return out


def bare(points: shell.ShellPoints) -> shell.ShellPoints:
    """The points as a project that labels only ground would hold them."""
    cls = np.where(np.isin(points.cls, LABELS), UNCLASSIFIED, points.cls).astype(np.int64)
    return replace(points, cls=cls)


def tall_points(points: shell.ShellPoints, box: Sequence[float], k: float) -> NDArray[np.bool_]:
    """The points ``TREE_HEIGHT_M`` or more above the ground surface the shell itself draws,
    whatever their class (ground apart). Empty where the project has no ground class."""
    xmin, ymin, xmax, ymax = box
    own = shell.own_roof_points(
        (points.x - xmin) * k,
        (points.y - ymin) * k,
        points.z,
        bare(points).cls,
        west=0.0,
        south=0.0,
        width=(xmax - xmin) * k,
        height=(ymax - ymin) * k,
    )
    if own is None:
        return np.zeros(points.x.size, dtype=bool)
    return np.asarray((own.hag >= TREE_HEIGHT_M) & (points.cls != lidar.GROUND), dtype=bool)


def tree_pins(
    x: NDArray[np.float64],
    y: NDArray[np.float64],
    tall: NDArray[np.bool_],
    building: NDArray[np.bool_],
    box: Sequence[float],
    k: float,
) -> list[tuple[float, float]]:
    """Up to :data:`TREE_PINS` spots (Mercator x, y) dense in tall points that are not a
    building's, the densest cells first. ``k`` is the metres a Mercator unit is here."""
    xmin, ymin, xmax, ymax = box
    width, height = (xmax - xmin) * k, (ymax - ymin) * k
    nx, ny = int(width // TREE_CELL_M), int(height // TREE_CELL_M)
    if nx < 1 or ny < 1:
        return []
    e, n = (x - xmin) * k, (y - ymin) * k
    trees = tall & ~building
    i = np.clip((e[trees] / TREE_CELL_M).astype(np.int64), 0, nx - 1)
    j = np.clip((n[trees] / TREE_CELL_M).astype(np.int64), 0, ny - 1)
    count = np.bincount(i * ny + j, minlength=nx * ny).reshape(nx, ny)
    be, bn = e[building], n[building]
    picked: list[tuple[float, float]] = []
    for flat in np.argsort(-count, axis=None, kind="stable"):
        a, b = divmod(int(flat), ny)
        if count[a, b] < TREE_POINTS or len(picked) >= TREE_PINS:
            break
        ce, cn = (a + 0.5) * TREE_CELL_M, (b + 0.5) * TREE_CELL_M
        if min(ce, cn, width - ce, height - cn) < TREE_EDGE_M:
            continue
        if be.size and float(np.hypot(be - ce, bn - cn).min()) < TREE_CLEAR_M:
            continue
        if any(math.hypot(ce - pe, cn - pn) < TREE_APART_M for pe, pn in picked):
            continue
        picked.append((ce, cn))
    return [(xmin + ce / k, ymin + cn / k) for ce, cn in picked]


def made_up_footprint(x: float, y: float, k: float) -> dict[str, Any]:
    """A square footprint of :data:`TREE_FOOTPRINT_M2` centred on a spot (Mercator x, y), as
    the gather stores a footprint on record."""
    half = math.sqrt(TREE_FOOTPRINT_M2) / 2 / k
    corners = ((-half, -half), (half, -half), (half, half), (-half, half))
    ring = [list(from_mercator(x + dx, y + dy)) for dx, dy in corners]
    return {"name": "a made-up footprint", "area_m2": TREE_FOOTPRINT_M2, "outline": ring}


def brief(kept: shell.Kept, structure: Mapping[str, Any] | None) -> dict[str, Any]:
    """What a read came to: the roof, and the product's two checks against the footprint."""
    s = kept.shell
    out: dict[str, Any] = {"code": s.code, "drafted": s.roof_plan_m2 is not None}
    if s.roof_plan_m2 is None:
        return out
    rec = shell.as_record(s)
    out.update(
        {
            "classification": s.classification,
            "rough": kept.rough is not None,
            "roof_m2": round(s.roof_plan_m2, 1),
            "eave_main_m": None if s.eave_main_m is None else round(s.eave_main_m, 2),
            "kept_to_footprint": kept.note is not None,
        }
    )
    size = md.size_verdict(rec, structure)
    if size is not None:
        out["size"] = {"ratio": float(size.ratio), "agrees": size.agrees}
    shape = md.shape_verdict(rec, structure, md.SHAPE_RULE)
    if shape is not None:
        out["shape"] = {
            "agrees": shape.agrees,
            "aligned_iou": round(float(shape.measures.aligned_iou), 3),
        }
    return out


def read(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    limit: float | None,
    *,
    rereads: bool = False,
) -> dict[str, Any]:
    """One read as the gather makes it. ``limit``: ``None`` is the read with the setting
    off; a number is the setting on with that limit. ``rereads``: also the nine wall-height
    re-reads of a roof that was drafted."""
    box = lc.mercator_box(box_lonlat)
    how = {"shift_m": shift, **dsc.product_how(settings, settings.geo_lidar_outline)}
    kept = shell.derive_kept(
        points,
        pin[0],
        pin[1],
        box,
        structure,
        when=settings.geo_shell_keep,
        by=settings.geo_shell_keep_by,
        rough="off" if limit is None else "retry",
        rough_std_m=shell.ROUGH_PLANAR_STD_M if limit is None else limit,
        **how,
    )
    out = brief(kept, structure)
    if rereads and kept.shell.eave_main_m is not None and settings.geo_shell_height_reads > 1:
        heights = [
            shell.reread_one(points, pin[0], pin[1], box, i, **kept.how)
            for i in range(settings.geo_shell_height_reads)
        ]
        out["wall_height"] = shell.wall_height_record(shell.weigh_rereads(heights))
    return out


def no_building(row: Mapping[str, Any]) -> bool:
    return not row["drafted"] and row["code"] == E.GEO_SHELL_NO_BUILDING


def retries(
    points: shell.ShellPoints,
    pin: tuple[float, float],
    box_lonlat: Sequence[float],
    shift: tuple[float, float],
    structure: Mapping[str, Any] | None,
    settings: Settings,
    *,
    rereads: bool = False,
) -> dict[str, Any]:
    """Today's read, and each limit's where today's found no building."""
    today = read(points, pin, box_lonlat, shift, structure, settings, None)
    out: dict[str, Any] = {"today": today}
    if no_building(today):
        out["retry"] = {
            f"{limit:g}": read(
                points, pin, box_lonlat, shift, structure, settings, limit, rereads=rereads
            )
            for limit in LIMITS
        }
    return out


def house_row(spec: Spec, same: bool) -> dict[str, Any]:
    settings = Settings()
    points = measure_points.load_points(spec.points)
    args = (points, spec.pin, spec.box_lonlat, spec.shift, spec.structure, settings)
    out = retries(*args, rereads=True)
    out["has_building_class"] = bool((points.cls == lidar.BUILDING).any())
    if same and out["today"]["drafted"]:
        on = replace_setting(settings)
        a = dsc.derive_record(points, spec.pin, spec.box_lonlat, spec.shift, spec.structure,
                              settings.geo_lidar_outline, settings)  # fmt: skip
        b = dsc.derive_record(points, spec.pin, spec.box_lonlat, spec.shift, spec.structure,
                              on.geo_lidar_outline, on)  # fmt: skip
        out["same_record"] = a == b
    return out


def replace_setting(settings: Settings) -> Settings:
    return settings.model_copy(update={"geo_shell_rough_roofs": "retry"})


def control_row(spec: Spec) -> dict[str, Any] | None:
    """The two controls of one labelled house; ``None`` where the project's own building
    class did not find the house (no truth to take the labels off)."""
    settings = Settings()
    points = measure_points.load_points(spec.points)
    args = (spec.pin, spec.box_lonlat, spec.shift, spec.structure, settings)
    labelled = read(points, *args, None)
    if labelled.get("classification") != "lidar":
        return None
    without = bare(points)
    out: dict[str, Any] = {"labelled": labelled, "house": retries(without, *args), "trees": []}
    box = lc.mercator_box(spec.box_lonlat)
    k = math.cos(math.radians(spec.pin[1]))
    tall, building = tall_points(points, box, k), points.cls == lidar.BUILDING
    for x, y in tree_pins(points.x, points.y, tall, building, box, k):
        lon, lat = from_mercator(x, y)
        # The spot was picked in the points' own frame: no datum shift.
        on_record = made_up_footprint(x, y, k)
        out["trees"].append(
            retries(without, (lon, lat), spec.box_lonlat, lidar.NO_SHIFT, on_record, settings)
        )
    return out


def _house(job: tuple[Spec, bool]) -> tuple[str, dict[str, Any]]:
    return job[0].name, house_row(*job)


def _control(spec: Spec) -> tuple[str, dict[str, Any] | None]:
    return spec.name, control_row(spec)


# ------------------------------------------------------------------ the tables


def is_draft(got: Mapping[str, Any]) -> bool:
    """A roof the draft step would be handed: one found, with no refusal on the shell (a roof
    cut at the edge of the area read, under trees or taller than a house is refused there)."""
    return bool(got["drafted"]) and got["code"] is None


COUNTS: Final = (
    "read_again",
    "found",
    "refused",
    "drafted",
    "size_agrees",
    "size_refuses",
    "shape_agrees",
    "shape_flags",
    "no_footprint",
    "unmarked",
)


def _limit_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per limit, over rows that found no building today: how many a second read finds a
    roof on, how many of those the shell itself refuses, and of the drafts left how the two
    checks against the footprint on record fall. ``unmarked`` is a draft both checks agree
    with: the row would carry only the sentence that the roof came from the second read."""
    out: dict[str, dict[str, int]] = {}
    for limit in LIMITS:
        key = f"{limit:g}"
        got = [r["retry"][key] for r in rows if "retry" in r]
        found = [g for g in got if g["drafted"]]
        drafts = [g for g in found if is_draft(g)]

        def said(check: str, value: bool, drafts: list[Any] = drafts) -> int:
            return sum(1 for g in drafts if g.get(check, {}).get("agrees") is value)

        out[key] = {
            "read_again": len(got),
            "found": len(found),
            "refused": len(found) - len(drafts),
            "drafted": len(drafts),
            "size_agrees": said("size", True),
            "size_refuses": said("size", False),
            "shape_agrees": said("shape", True),
            "shape_flags": said("shape", False),
            "no_footprint": sum(1 for g in drafts if "size" not in g),
            "unmarked": sum(
                1
                for g in drafts
                if g.get("size", {}).get("agrees") and g.get("shape", {}).get("agrees")
            ),
        }
    return out


def summarize_houses(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    rows = list(houses.values())
    refused = sorted(n for n, r in houses.items() if "retry" in r)
    checked = [r for r in rows if "same_record" in r]
    return {
        "houses": len(rows),
        "drafted_today": sum(1 for r in rows if r["today"]["drafted"]),
        "no_building_today": refused,
        "refused_otherwise_today": sorted(
            n for n, r in houses.items() if r["today"]["drafted"] and not is_draft(r["today"])
        ),
        "limits": _limit_counts(rows),
        "same": {
            "checked": len(checked),
            "differ": sorted(n for n, r in houses.items() if r.get("same_record") is False),
        },
    }


def summarize_controls(controls: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    house = [c["house"] for c in controls.values()]
    trees = [t for c in controls.values() for t in c["trees"]]
    ratio: dict[str, list[float]] = {f"{limit:g}": [] for limit in LIMITS}
    for c in controls.values():
        truth = c["labelled"].get("roof_m2")
        for key, got in c["house"].get("retry", {}).items():
            if got["drafted"] and truth:
                ratio[key].append(round(got["roof_m2"] / truth, 3))
    return {
        "houses": len(house),
        "house_drafted_today": sum(1 for r in house if r["today"]["drafted"]),
        "house_no_building_today": sum(1 for r in house if "retry" in r),
        "house_limits": _limit_counts(house),
        "house_roof_over_labelled": {k: sorted(v) for k, v in ratio.items()},
        "tree_spots": len(trees),
        "tree_drafted_today": sum(1 for r in trees if is_draft(r["today"])),
        "tree_unmarked_today": sum(
            1
            for r in trees
            if is_draft(r["today"])
            and r["today"].get("size", {}).get("agrees")
            and r["today"].get("shape", {}).get("agrees")
        ),
        "tree_refused_today": sum(
            1 for r in trees if r["today"]["drafted"] and not is_draft(r["today"])
        ),
        "tree_no_building_today": sum(1 for r in trees if "retry" in r),
        "tree_limits": _limit_counts(trees),
    }


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return out


LIMIT_HEAD: Final = (
    "Limit (m)",
    "Read again",
    "A roof found",
    "Refused by the shell",
    "Drafted",
    "Size agrees",
    "Size refuses",
    "Shape agrees",
    "Shape flags",
    "No footprint",
    "Both checks agree",
)


def _cell(got: Mapping[str, Any]) -> str:
    if not got["drafted"]:
        return f"refused ({str(got['code'])[-3:]})"
    size, shape = got.get("size"), got.get("shape")
    parts = [f"{got['roof_m2']:g} m2", f"eave {got['eave_main_m']}"]
    if got["code"] is not None:
        parts.insert(0, f"refused ({str(got['code'])[-3:]})")
    if size is not None:
        parts.append(
            f"x{size['ratio']:g} of the footprint" + ("" if size["agrees"] else " (refused)")
        )
    if shape is not None:
        parts.append(
            "shape agrees" if shape["agrees"] else f"shape differs ({shape['aligned_iou']})"
        )
    return ", ".join(parts)


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# A second read with a looser flatness limit (EVAL_REPORT 209)", ""]
    h, c = doc.get("houses"), doc.get("controls")
    if h is not None:
        s = h["summary"]
        lines += [
            f"Stored houses: {s['houses']}; drafted today {s['drafted_today']}; no building "
            f"found today {len(s['no_building_today'])}. Read with the setting on, "
            f"{s['same']['checked']} drafted houses checked, {len(s['same']['differ'])} differ.",
            "",
        ]
        lines += _table(
            LIMIT_HEAD,
            [[k, *v.values()] for k, v in s["limits"].items()],
        )
        lines += ["", "## Each house that found no building today", ""]
        lines += _table(
            ["House", *(f"{limit:g} m" for limit in LIMITS)],
            [
                [name, *(_cell(h["rows"][name]["retry"][f"{limit:g}"]) for limit in LIMITS)]
                for name in s["no_building_today"]
            ],
        )
        lines += ["", "## Wall height of the roofs read again (nine re-reads)", ""]
        rows = []
        for name in s["no_building_today"]:
            for limit in LIMITS:
                got = h["rows"][name]["retry"][f"{limit:g}"]
                wall = got.get("wall_height")
                if wall is not None:
                    found = [v for v in wall["heights_m"] if v is not None]
                    spread = f"{min(found):.2f} to {max(found):.2f}" if found else "none"
                    rows.append(
                        [
                            name,
                            f"{limit:g}",
                            got["eave_main_m"],
                            f"{len(found)} of {len(wall['heights_m'])}",
                            spread,
                            "yes" if wall.get("steady") else "no",
                        ]
                    )
        lines += _table(
            ["House", "Limit (m)", "Main eave (m)", "Re-reads found", "Range (m)", "Steady"], rows
        )
        lines.append("")
    if c is not None:
        s = c["summary"]
        lines += [
            "## Controls: labelled projects with the labels taken off",
            "",
            f"Houses: {s['houses']}; drafted with no labels today {s['house_drafted_today']}; "
            f"no building found {s['house_no_building_today']}.",
            "",
        ]
        lines += _table(
            LIMIT_HEAD,
            [[k, *v.values()] for k, v in s["house_limits"].items()],
        )
        lines += ["", "Roof found over the labelled roof, each house read again:", ""]
        lines += [f"- {k} m: {v}" for k, v in s["house_roof_over_labelled"].items()]
        lines += [
            "",
            f"Tree spots: {s['tree_spots']}, each given a made-up footprint of "
            f"{TREE_FOOTPRINT_M2:g} m2. Today's read: a roof drafted on "
            f"{s['tree_drafted_today']} (both checks agree on {s['tree_unmarked_today']}), "
            f"refused by the shell on {s['tree_refused_today']}, no building found on "
            f"{s['tree_no_building_today']}. The second read, on those "
            f"{s['tree_no_building_today']}:",
            "",
        ]
        lines += _table(LIMIT_HEAD, [[k, *v.values()] for k, v in s["tree_limits"].items()])
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------ the stages


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _chosen(args: argparse.Namespace) -> list[Spec]:
    every = specs()
    names = args.only or sorted(every)
    return [every[n] for n in names][: args.limit]


def run_houses(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    jobs = [(spec, bool(args.same)) for spec in _chosen(args)]
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        rows = dict(pool.map(_house, jobs))
    for name, row in rows.items():
        rec.case(name, "passed", detail={"code": row["today"]["code"], "retry": "retry" in row})
    summary = summarize_houses(rows)
    _write(args.out / "houses.json", {"stage": "houses", "summary": summary, "rows": rows})
    print(f"houses {summary['houses']}: no building today {summary['no_building_today']}")
    print(json.dumps(summary["limits"]))
    rec.finish({"houses": summary["houses"], "no_building": len(summary["no_building_today"])})
    return 0


def run_controls(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        got = dict(pool.map(_control, _chosen(args)))
    rows = {name: row for name, row in got.items() if row is not None}
    for name, row in rows.items():
        rec.case(name, "passed", detail={"trees": len(row["trees"])})
    summary = summarize_controls(rows)
    _write(args.out / "controls.json", {"stage": "controls", "summary": summary, "rows": rows})
    print(json.dumps({k: v for k, v in summary.items() if k != "house_roof_over_labelled"}))
    rec.finish({"houses": summary["houses"], "tree_spots": summary["tree_spots"]})
    return 0


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    doc: dict[str, Any] = {"limits": list(LIMITS), "product_limit": shell.ROUGH_PLANAR_STD_M}
    for run in args.runs:
        for name in ("houses", "controls"):
            path = run / f"{name}.json"
            if path.is_file():
                # The tables are counted again from the stored rows, so a report always
                # counts as this file does now.
                rows = _read(path)["rows"]
                count = summarize_houses if name == "houses" else summarize_controls
                doc[name] = {"stage": name, "summary": count(rows), "rows": rows}
    _write(args.out / "rough_roofs.json", doc)
    (args.out / "rough_roofs.md").write_text(markdown(doc), encoding="utf-8")
    for name in ("houses", "controls"):
        if name in doc:
            rec.case(name, "passed", detail={"rows": len(doc[name]["rows"])})
    print(args.out / "rough_roofs.md")
    rec.finish({name: len(doc[name]["rows"]) for name in ("houses", "controls") if name in doc})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.rough_roofs", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    for name, text in (("houses", "the stored houses"), ("controls", "labels taken off")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--only", nargs="*", help="these houses only")
        s.add_argument("--limit", type=int)
        s.add_argument("--jobs", type=int, default=4)
        s.add_argument("--out", type=Path, required=True)
        if name == "houses":
            s.add_argument("--same", action="store_true", help="compare drafted houses' records")
    r = sub.add_parser("report", help="the tables over the stages")
    r.add_argument("--runs", type=Path, nargs="+", required=True)
    r.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "houses":
        return run_houses(args)
    if args.stage == "controls":
        return run_controls(args)
    return run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
