"""``python -m evals.upper_roof``: does part of the roof start a storey above the wall height
the lidar draft uses? (EVAL_REPORT 206).

**The question.** The siding draft is the wall's length times one wall height, the shell's main
eave (:func:`basis.geo.shell.main_eave`): the highest level holding a quarter of the *outline's*
eave length. A taller block whose own eaves are not on the outline is not seen by that rule:
a two-storey block inside a wrap-around porch (the porch's eave is the outline), or one whose
eaves end on lower wings and whose outline sides are gable ends. The nine wall-height re-reads
(section 135) agree on such a house, on the lower height. This harness reads, from the same
stored points, how much of the roof sits on planes that start a level above the main eave
(:func:`basis.geo.shell.upper_roof_of`) and counts the houses each candidate rule would mark.

**The houses** (``--set``):

* ``measured``: the HABS houses with a measured eave (section 105); the product's wall height is
  within 10 % of the drawing on each (section 135.3), so a rule should mark none of them.
* ``population``: the coverage run's stored houses (section 130), as the product drafts them
  today. No truth: a marked house is opened and read (``--readings``).
* ``heldout``: the Fairfax houses of section 128 (``site_truth/lidar``), read only after the
  rule in :mod:`basis.geo.shell` was written.
* ``folder``: one house from a folder holding ``points.npz``, ``points.json`` and
  ``gather.json`` (a study's gather: pin, box and footprint on record), for a house found by
  a study.

**The candidates** (:func:`candidates`): the share of the roof's planed returns on planes that
start ``gap`` metres or more above the main eave, with and without the slope floor, marked from
each share in :data:`SHARES`. The product's rule is one of them (:data:`PRODUCT`).

**Readings** (``--readings``, a private file ``{"house": {"read": "taller" | "unclear" |
"not taller", "note": ...}}``): one reader's reading of a marked house's roof returns drawn by
height (``draw``). Not a measured truth.

Reads stored points only: no network, no paid call. Every file this writes goes under the
private data directory (the houses are private homes).

Usage (from ``backEnd/``)::

    uv run python -m evals.upper_roof houses --set population --out RUN/population
    uv run python -m evals.upper_roof report --runs RUN/measured RUN/population --out RUN/report
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.config import Settings
from basis.geo import datum, shell, structures
from evals import draft_shape_check as dsc
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import measure_truth as mt

COMPONENT: Final = "upper_roof"
VERSION: Final = "v1"
DATA: Final = Path(os.environ.get("BASIS_EVAL_DATA_DIR") or Path.home() / "basis-eval-data")
HABS_POINTS: Final = DATA / "measure_truth" / "geo"
FAIRFAX: Final = DATA / "site_truth" / "lidar"
SETS: Final = ("measured", "population", "heldout", "folder")

SHARES: Final = (0.10, 0.15, 0.20, 0.25, 0.30)
SLOPES: Final = (0.0, shell.UPPER_ROOF_SLOPE_DEG)
GAPS: Final = (1.0, shell.LEVEL_GAP_M, 2.0)
#: The product's rule among the candidates: (slope floor, gap, share).
PRODUCT: Final = (shell.UPPER_ROOF_SLOPE_DEG, shell.LEVEL_GAP_M, shell.UPPER_ROOF_SHARE)
READS: Final = ("taller", "unclear", "not taller")


def _write(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ one house


def plane_feet(
    z_above_ground: NDArray[np.float64],
    plane_of: NDArray[np.int64],
    planes: Sequence[tuple[NDArray[np.float64], float]],
) -> list[dict[str, float]]:
    """Each roof plane's returns, slope and the height it starts at, as
    :func:`basis.geo.shell.upper_roof_of` reads them (the candidates vary its constants)."""
    out: list[dict[str, float]] = []
    for k, (normal, _) in enumerate(planes):
        mine = plane_of == k
        n = int(mine.sum())
        if n == 0:
            continue
        cos = min(1.0, abs(float(normal[2])) / float(np.linalg.norm(normal)))
        out.append(
            {
                "returns": n,
                "slope_deg": round(math.degrees(math.acos(cos)), 2),
                "foot_m": round(
                    float(np.percentile(z_above_ground[mine], shell.UPPER_ROOF_FOOT_PCT)), 3
                ),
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
    """One house as the product drafts it, its roof planes' feet, and the product's own
    upper-roof note. ``refused``: no main eave to compare with."""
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
    out: dict[str, Any] = {"code": s.code, "seconds": {"derive": round(derive_s, 3)}}
    started = time.perf_counter()
    upper = shell.upper_roof(s, seen, kept.how)
    out["seconds"]["upper_roof"] = round(time.perf_counter() - started, 3)
    if upper is None or s.eave_main_m is None or s.ground_elevation_m is None:
        out["refused"] = True
        return out
    assert seen.building is not None and seen.east is not None
    assert seen.north is not None and seen.z is not None
    on = seen.building
    pts = np.column_stack([seen.east[on], seen.north[on], seen.z[on]])
    planes, plane_of = shell._planes_on(
        pts,
        int(kept.how.get("plane_seed", shell.RANSAC_SEED)),
        kept.how.get("wall_planes", "keep"),
        float(kept.how.get("wall_angle_deg", shell.WALL_ANGLE_DEG)),
    )
    eaves = sorted(
        (float(e.height_m), e.length_m) for e in s.edges if e.kind == "eave" and e.height_m
    )
    total = sum(w for _, w in eaves)
    above = sum(w for h, w in eaves if h - s.eave_main_m > shell.LEVEL_GAP_M)
    out.update(
        {
            "eave_main_m": round(s.eave_main_m, 3),
            "ridge_m": None if s.ridge_m is None else round(s.ridge_m, 3),
            "stories_estimate": s.stories_estimate,
            "outline": s.outline_method,
            "kept_to_footprint": kept.note is not None,
            "eave_length_m": round(total, 2),
            "eave_above_share": round(above / total, 4) if total else None,
            "planes": plane_feet(pts[:, 2] - s.ground_elevation_m, plane_of, planes),
            "upper_roof": shell.upper_roof_record(upper),
        }
    )
    return out


def share_under(row: Mapping[str, Any], slope_deg: float, gap_m: float) -> float | None:
    """A candidate's share for one house: the returns on planes at least ``slope_deg`` steep
    that start ``gap_m`` or more above the main eave, over all the returns on a plane."""
    planes = row.get("planes")
    if row.get("refused") or not planes:
        return None
    total = sum(p["returns"] for p in planes)
    up = sum(
        p["returns"]
        for p in planes
        if p["slope_deg"] >= slope_deg and p["foot_m"] - row["eave_main_m"] >= gap_m
    )
    return up / total if total else None


def marked_by(row: Mapping[str, Any], slope_deg: float, gap_m: float, share: float) -> bool:
    got = share_under(row, slope_deg, gap_m)
    return got is not None and got >= share


# ------------------------------------------------------------------ the sets


def measured_houses(
    settings: Settings, points_dir: Path = HABS_POINTS
) -> dict[str, dict[str, Any]]:
    """The HABS houses with stored points and a measured eave, each with the drawing's eave."""
    out: dict[str, dict[str, Any]] = {}
    for h in mt.load_all():
        sub = points_dir / h.id
        if h.heights.eave is None or not (sub / "points.npz").is_file():
            continue
        pin = (h.location.lon, h.location.lat)
        structure = None
        if (sub / "structures.json").is_file():
            found = structures.pick(_read(sub / "structures.json").get("features") or [], pin)
            structure = None if found is None else structures.as_record(found)
        meta = _read(sub / "points.json")
        row = read_house(
            measure_points.load_points(sub),
            pin,
            meta["box_lonlat"],
            datum.lidar_shift_m(pin[1], pin[0]),
            structure,
            settings,
        )
        row["measured_eave_m"] = round(h.heights.eave.above_grade_ft * 0.3048, 3)
        row["standing"] = h.standing.status
        out[h.id] = row
    return out


def population_houses(settings: Settings, limit: int | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for name, h in sorted(dsc.load_houses().items()):
        if limit is not None and len(out) >= limit:
            break
        box = h.lidar.get("box_lonlat")
        if h.points is None or not box:
            continue
        out[name] = read_house(
            measure_points.load_points(h.points), h.pin, box, h.shift, h.structure, settings
        )
    return out


def heldout_houses(settings: Settings, folder: Path = FAIRFAX) -> dict[str, dict[str, Any]]:
    """The Fairfax houses: the pin and box their points were read with, no footprint on
    record kept (so no second read to it)."""
    out: dict[str, dict[str, Any]] = {}
    for sub in sorted(p for p in folder.iterdir() if (p / "points.npz").is_file()):
        meta = _read(sub / "points.json")
        pin = (float(meta["pin"][0]), float(meta["pin"][1]))
        out[sub.name] = read_house(
            measure_points.load_points(sub),
            pin,
            meta["box_lonlat"],
            datum.lidar_shift_m(pin[1], pin[0]),
            None,
            settings,
        )
    return out


def folder_house(settings: Settings, folder: Path) -> dict[str, Any]:
    """One house from a study's gather: ``gather.json`` holds ``pin`` (``lon``, ``lat``) and
    ``lidar`` (``box_lonlat``, ``structure``)."""
    g = _read(folder / "gather.json")
    pin = (float(g["pin"]["lon"]), float(g["pin"]["lat"]))
    structure = g["lidar"].get("structure")
    return read_house(
        measure_points.load_points(folder),
        pin,
        g["lidar"]["box_lonlat"],
        datum.lidar_shift_m(pin[1], pin[0]),
        structure if isinstance(structure, Mapping) and structure.get("outline") else None,
        settings,
    )


# ------------------------------------------------------------------ the tables


def candidates(sets: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """Every candidate rule, and the houses of each set it marks."""
    rows: list[dict[str, Any]] = []
    for slope in SLOPES:
        for gap in GAPS:
            for share in SHARES:
                row: dict[str, Any] = {
                    "slope_deg": slope,
                    "gap_m": gap,
                    "share": share,
                    "product": (slope, gap, share) == PRODUCT,
                }
                for name, houses in sets.items():
                    row[name] = sorted(
                        h for h, r in houses.items() if marked_by(r, slope, gap, share)
                    )
                rows.append(row)
    return rows


def summarize(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """A set under the product's rule: how many houses have a main eave, how many are marked,
    and each marked house's numbers."""
    read = {h: r for h, r in houses.items() if not r.get("refused")}
    marked = {h: r for h, r in read.items() if r["upper_roof"]["marked"]}
    seconds = sorted(r["seconds"]["upper_roof"] for r in read.values())
    return {
        "houses": len(houses),
        "with_main_eave": len(read),
        "marked": sorted(marked),
        "eave_above_any": sorted(
            h for h, r in read.items() if (r.get("eave_above_share") or 0) > 0
        ),
        "rows": {
            h: {
                "eave_main_m": r["eave_main_m"],
                "ridge_m": r["ridge_m"],
                "share": r["upper_roof"]["share"],
                "upper_m": r["upper_roof"]["height_m"],
                "eave_above_share": r.get("eave_above_share"),
            }
            for h, r in sorted(marked.items())
        },
        "seconds_median": seconds[len(seconds) // 2] if seconds else None,
        "seconds_max": seconds[-1] if seconds else None,
    }


def read_counts(marked: Sequence[str], readings: Mapping[str, Any]) -> dict[str, int]:
    """The marked houses by their reading; ``not read`` where the reader has none."""
    out = dict.fromkeys((*READS, "not read"), 0)
    for h in marked:
        got = readings.get(h)
        read = got.get("read") if isinstance(got, Mapping) else None
        out[read if read in READS else "not read"] += 1
    return out


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# Upper roof: the roof that starts a level above the wall height", ""]
    for name, s in doc["sets"].items():
        lines += [
            f"## {name}",
            "",
            f"{s['with_main_eave']} of {s['houses']} houses have a main eave; the product's rule "
            f"marks {len(s['marked'])}. Reading: {doc['readings'].get(name)}. "
            f"Seconds a house: median {s['seconds_median']}, most {s['seconds_max']}.",
            "",
        ]
        lines += _table(
            [
                "House",
                "Wall height read (m)",
                "Ridge (m)",
                "Roof starting above",
                "Where it starts (m)",
            ],
            [
                [h, r["eave_main_m"], r["ridge_m"], f"{r['share'] * 100:.0f} %", r["upper_m"]]
                for h, r in s["rows"].items()
            ],
        )
        lines.append("")
    names = list(doc["sets"])
    lines += ["## Candidates", ""]
    lines += _table(
        ["Slope floor", "Gap (m)", "Share", *names, ""],
        [
            [
                c["slope_deg"],
                c["gap_m"],
                c["share"],
                *[len(c[n]) for n in names],
                "product" if c["product"] else "",
            ]
            for c in doc["candidates"]
        ],
    )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ stages


def run_houses(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings()
    if args.set == "measured":
        houses = measured_houses(settings)
    elif args.set == "population":
        houses = population_houses(settings, args.limit)
    elif args.set == "heldout":
        houses = heldout_houses(settings)
    else:
        if args.folder is None:
            raise SystemExit("--set folder needs --folder")
        houses = {args.name: folder_house(settings, args.folder)}
    for name, row in houses.items():
        note = row.get("upper_roof") or {}
        rec.case(name, "passed", detail={"code": row["code"], "marked": note.get("marked")})
    summary = summarize(houses)
    _write(args.out / "houses.json", {"set": args.set, "summary": summary, "houses": houses})
    marked = summary["marked"]
    print(f"{args.set}: {len(marked)} of {summary['with_main_eave']} marked {marked}")
    rec.finish({"houses": summary["houses"], "marked": len(summary["marked"])})
    return 0


def run_report(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    readings = _read(args.readings) if args.readings else {}
    sets: dict[str, dict[str, Any]] = {}
    for run in args.runs:
        got = _read(run / "houses.json")
        sets.setdefault(got["set"], {}).update(got["houses"])
    summaries = {name: summarize(houses) for name, houses in sets.items()}
    doc: dict[str, Any] = {
        "rule": {"slope_deg": PRODUCT[0], "gap_m": PRODUCT[1], "share": PRODUCT[2]},
        "sets": summaries,
        "candidates": candidates(sets),
        "readings": {
            name: read_counts(summary["marked"], readings) for name, summary in summaries.items()
        },
    }
    _write(args.out / "upper_roof.json", doc)
    (args.out / "upper_roof.md").write_text(markdown(doc), encoding="utf-8")
    for name, s in summaries.items():
        rec.case(name, "passed", detail={"marked": len(s["marked"]), "houses": s["with_main_eave"]})
    print(args.out / "upper_roof.md")
    rec.finish({name: len(s["marked"]) for name, s in summaries.items()})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m evals.upper_roof", description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    h = sub.add_parser("houses", help="read one set of houses")
    h.add_argument("--set", choices=SETS, required=True)
    h.add_argument("--folder", type=Path, help="with --set folder: the house's folder")
    h.add_argument("--name", default="house", help="with --set folder: the house's name")
    h.add_argument("--limit", type=int)
    h.add_argument("--out", type=Path, required=True)
    r = sub.add_parser("report", help="the tables over several runs")
    r.add_argument("--runs", type=Path, nargs="+", required=True)
    r.add_argument("--readings", type=Path)
    r.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    return run_houses(args) if args.stage == "houses" else run_report(args)


if __name__ == "__main__":
    raise SystemExit(main())
