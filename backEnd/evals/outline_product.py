"""``python -m evals.outline_product``: the lidar outline through the product's own code, with
``GEO_LIDAR_DATUM`` and ``GEO_LIDAR_OUTLINE`` off and on (EVAL_REPORT 129.1 and 129.2).

Sections 128.2 and 128.3 scored the datum move and the alpha shape as harness candidates: rings
built beside the product and moved after the fact. This run calls
:func:`basis.geo.shell.derive` itself, as the gather does, four ways (cells or alpha shape,
as the tiles place it or moved by :func:`basis.geo.datum.lidar_shift_m` at the house), and:

* on the Fairfax houses scores the drafted roof outline against the county's outline (the same
  houses, truth and metrics as :mod:`evals.outline_eval`), and checks that the product's ring
  is the harness candidate's, so the two sections measure one thing;
* on the HABS houses still standing unchanged scores the quantities the shell hands the study
  (walls' perimeter, long side, wall face, gutters, the roof's drawn plan) against the
  drawings, and reports where the datum move changes which building the pin picks.

It also measures one thing that is not built (:func:`grown_check`): the alpha shape's corners
are roof points, so the ring sits about half a point spacing inside the roof's edge and the
walls drawn from it come out short. The same ring grown by half a spacing is scored on both
sets, to say whether that is the cause.

Free: the cached points, the county outlines and the drawings only. It writes
``outline_product.md`` and ``.json`` and an eval-run record.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Final

from basis.geo import datum, lidar, shell
from basis.geo import outline as ol
from basis.geo.geometry import to_mercator
from evals import measure_points, record
from evals import measure_truth as mt
from evals import outline_eval as oe
from evals import site_truth as st
from evals.outline_points import house_outline, interior_point

COMPONENT: Final = "outline_product"
VERSION: Final = "v1"

#: The four ways the two settings combine: name, GEO_LIDAR_OUTLINE, GEO_LIDAR_DATUM.
SETUPS: Final[tuple[tuple[str, lidar.OutlineMethod, str], ...]] = (
    ("cells, as the tiles place it (today)", "grid", "off"),
    ("cells, moved to the pin's datum", "grid", "nad83"),
    ("alpha shape, as the tiles place it", "alpha", "off"),
    ("alpha shape, moved to the pin's datum", "alpha", "nad83"),
)
BASELINE: Final = SETUPS[0][0]
HARNESS_OF: Final = {"grid": "grid-0.5", "alpha": "alpha-1.5L"}
M_TO_FT: Final = 1 / 0.3048
SQM_TO_SF: Final = M_TO_FT * M_TO_FT
HABS_PAIRS: Final = {
    "roof_plan_drawn_m2": ("roof_plan_sf", SQM_TO_SF),
    "perimeter_m": ("perimeter_ft", M_TO_FT),
    "long_side_m": ("long_side_ft", M_TO_FT),
    "wall_face_m2": ("wall_area_gross_sf", SQM_TO_SF),
    "gutter_m": ("gutter_ft", M_TO_FT),
}


def _box(meta: dict[str, Any]) -> tuple[float, float, float, float]:
    x0, y0 = to_mercator(meta["box_lonlat"][0], meta["box_lonlat"][1])
    x1, y1 = to_mercator(meta["box_lonlat"][2], meta["box_lonlat"][3])
    return (x0, y0, x1, y1)


def derive(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    outline: lidar.OutlineMethod,
    datum_setting: str,
) -> tuple[shell.Shell, float]:
    """The shell as the gather derives it under the two settings, and the seconds it took."""
    shift = datum.lidar_shift_m(lat, lon) if datum_setting == "nad83" else lidar.NO_SHIFT
    started = time.perf_counter()
    s = shell.derive(points, lon, lat, box, shift_m=shift, outline=outline)
    return s, time.perf_counter() - started


def fairfax_inputs(
    folder: Path, truth_dir: Path, wanted: set[str]
) -> Iterator[tuple[str, shell.ShellPoints, float, float, tuple[float, float, float, float]]]:
    """The points, pin and box :func:`evals.outline_eval.fairfax_cases` gave ``rebuild`` for
    each scored house."""
    for parcel in st.load_all(truth_dir):
        if parcel.id not in wanted:
            continue
        sub = folder / parcel.id
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        found = house_outline(parcel, sub)
        assert found is not None
        lon, lat = interior_point(found[1])
        yield parcel.id, measure_points.load_points(sub), lon, lat, _box(meta)


def same_ring(a: Sequence[Sequence[float]], b: Sequence[Sequence[float]], tol: float) -> bool:
    return len(a) == len(b) and all(
        math.dist((p[0], p[1]), (q[0], q[1])) <= tol for p, q in zip(a, b, strict=True)
    )


def fairfax(folder: Path, truth_dir: Path) -> dict[str, Any]:
    cases, left = oe.fairfax_cases(folder, truth_dir)
    by_id = {c.id: c for c in cases}
    scores: dict[str, list[dict[str, float]]] = {name: [] for name, _, _ in SETUPS}
    seconds: dict[str, list[float]] = {name: [] for name, _, _ in SETUPS}
    drawn: dict[str, list[str]] = {name: [] for name, _, _ in SETUPS}
    matches: dict[str, int] = {name: 0 for name, _, _ in SETUPS}
    shifts: list[tuple[float, float]] = []
    for pid, points, lon, lat, box in fairfax_inputs(folder, truth_dir, set(by_id)):
        case = by_id[pid]
        shift = datum.lidar_shift_m(lat, lon)
        shifts.append(shift)
        for name, outline, setting in SETUPS:
            s, took = derive(points, lon, lat, box, outline, setting)
            ring = list(s.roof_outline_m)
            scores[name].append(oe.shape_metrics(ring, case.truth))
            seconds[name].append(took)
            drawn[name].append(s.outline_method)
            # The harness candidate, moved by the same shift where the setting is on.
            want = case.rings[HARNESS_OF[outline]][0]
            if setting == "nad83":
                want = oe.shifted(want, shift[0], shift[1])
            matches[name] += same_ring(ring, want, 1e-6)
    base = scores[BASELINE]
    rows = []
    for name, outline, setting in SETUPS:
        got = scores[name]
        row: dict[str, Any] = {
            "setup": name,
            "GEO_LIDAR_OUTLINE": outline,
            "GEO_LIDAR_DATUM": setting,
            "n": len(got),
            "iou_mean": statistics.fmean(g["iou"] for g in got),
            "iou_median": statistics.median(g["iou"] for g in got),
            "iou_worst": min(g["iou"] for g in got),
            "dist_mean_m": statistics.fmean(g["dist_mean_m"] for g in got),
            "dist_p95_m": statistics.fmean(g["dist_p95_m"] for g in got),
            "area_abs_pct": statistics.fmean(abs(g["area_pct"]) for g in got),
            "area_signed_pct": statistics.fmean(g["area_pct"] for g in got),
            "perimeter_abs_pct": statistics.fmean(abs(g["perimeter_pct"]) for g in got),
            "perimeter_signed_pct": statistics.fmean(g["perimeter_pct"] for g in got),
            "east_median_m": statistics.median(g["centroid_east_m"] for g in got),
            "north_median_m": statistics.median(g["centroid_north_m"] for g in got),
            "seconds_median": statistics.median(seconds[name]),
            "drawn_alpha": sum(d == "alpha" for d in drawn[name]),
            "ring_is_the_harness_candidate": matches[name],
            "iou_vs_today": oe.paired([b["iou"] for b in base], [g["iou"] for g in got]),
            "better_worse": [
                sum(g["iou"] > b["iou"] + 1e-9 for g, b in zip(got, base, strict=True)),
                sum(g["iou"] < b["iou"] - 1e-9 for g, b in zip(got, base, strict=True)),
            ],
        }
        rows.append(row)
    return {
        "houses": len(cases),
        "left_out": len(left),
        "shift_east_m": statistics.fmean(s[0] for s in shifts),
        "shift_north_m": statistics.fmean(s[1] for s in shifts),
        "rows": rows,
    }


def quantities(s: shell.Shell) -> dict[str, float | None]:
    return {
        "roof_plan_drawn_m2": ol.signed_area(list(s.roof_outline_m)) if s.roof_outline_m else None,
        "perimeter_m": s.perimeter_m,
        "long_side_m": s.long_side_m,
        "wall_face_m2": s.wall_face_m2,
        "gutter_m": s.gutter_m,
    }


def habs(folder: Path, truth_dir: Path) -> dict[str, Any]:
    per_house: dict[str, dict[str, dict[str, Any]]] = {}
    truths: dict[str, dict[str, float]] = {}
    for house in mt.load_all(truth_dir):
        sub = folder / house.id
        if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        points = measure_points.load_points(sub)
        truths[house.id] = {k: v.value for k, v in mt.truths(house).items()}
        per_house[house.id] = {}
        for name, outline, setting in SETUPS:
            s, took = derive(
                points, house.location.lon, house.location.lat, _box(meta), outline, setting
            )
            per_house[house.id][name] = {
                "code": s.code,
                "drawn": s.outline_method,
                "seconds": took,
                "building_points": s.building_points,
                **quantities(s),
            }
    rows = []
    for name, outline, setting in SETUPS:
        for qty, (truth_key, factor) in HABS_PAIRS.items():
            errs: list[tuple[str, float, float]] = []
            for hid, got in per_house.items():
                t = truths[hid].get(truth_key)
                value = got[name].get(qty)
                base = got[BASELINE].get(qty)
                if t is None or value is None or base is None:
                    continue
                errs.append((hid, (value * factor - t) / t * 100, (base * factor - t) / t * 100))
            if not errs:
                continue
            rows.append(
                {
                    "setup": name,
                    "GEO_LIDAR_OUTLINE": outline,
                    "GEO_LIDAR_DATUM": setting,
                    "quantity": truth_key,
                    "n": len(errs),
                    "signed_pct": statistics.fmean(e[1] for e in errs),
                    "abs_pct": statistics.fmean(abs(e[1]) for e in errs),
                    "worst_abs_pct": max(abs(e[1]) for e in errs),
                    "today_abs_pct": statistics.fmean(abs(e[2]) for e in errs),
                    "abs_vs_today": oe.paired([abs(e[2]) for e in errs], [abs(e[1]) for e in errs]),
                    "per_house_pct": {e[0]: e[1] for e in errs},
                }
            )
    # Where moving the points changes the building the pin picks (its points differ).
    repicked = sorted(
        hid
        for hid, got in per_house.items()
        if got[SETUPS[1][0]]["building_points"] != got[BASELINE]["building_points"]
    )
    return {"houses": sorted(per_house), "repicked_by_the_datum": repicked, "rows": rows}


GROWN: Final = (0.0, 0.5, 1.0)  # point spacings the alpha ring is grown by


def grown_check(args: argparse.Namespace) -> dict[str, Any]:
    """Not built: the harness's alpha ring grown outward by 0, 0.5 and 1 point spacings, scored
    on both sets (the Fairfax rings moved to the pin's datum), with everything downstream of
    the ring the product's (:func:`evals.outline_eval.downstream`)."""
    cases, _ = oe.fairfax_cases(args.fairfax, args.fairfax_truth)
    by_id = {c.id: c for c in cases}
    fairfax_rows = []
    pins = {
        pid: (lon, lat)
        for pid, _, lon, lat, _ in fairfax_inputs(args.fairfax, args.fairfax_truth, set(by_id))
    }
    for by in GROWN:
        got = []
        for pid, (lon, lat) in pins.items():
            case = by_id[pid]
            ring = case.rings["alpha-1.5L"][0]
            if by:
                ring = shell.offset_inward_mitre(ring, -by * case.meta["spacing_m"]) or ring
            shift = datum.lidar_shift_m(lat, lon)
            got.append(oe.shape_metrics(oe.shifted(ring, shift[0], shift[1]), case.truth))
        fairfax_rows.append(
            {
                "grown_spacings": by,
                "n": len(got),
                "iou_mean": statistics.fmean(g["iou"] for g in got),
                "dist_mean_m": statistics.fmean(g["dist_mean_m"] for g in got),
                "area_abs_pct": statistics.fmean(abs(g["area_pct"]) for g in got),
                "area_signed_pct": statistics.fmean(g["area_pct"] for g in got),
                "perimeter_signed_pct": statistics.fmean(g["perimeter_pct"] for g in got),
            }
        )
    habs_rows: list[dict[str, Any]] = []
    errs: dict[tuple[float, str], list[tuple[str, float]]] = {}
    for house in mt.load_all(args.habs_truth):
        sub = args.habs / house.id
        if house.standing.status != "unchanged" or not (sub / "points.npz").is_file():
            continue
        meta = json.loads((sub / "points.json").read_text(encoding="utf-8"))
        b = oe.rebuild(
            measure_points.load_points(sub), house.location.lon, house.location.lat, _box(meta)
        )
        if b is None:
            continue
        truths = {k: v.value for k, v in mt.truths(house).items()}
        base = oe._alpha(b, 1.5)
        for by in GROWN:
            ring = (shell.offset_inward_mitre(base, -by * b.spacing) or base) if by else base
            d = oe.downstream(b, ring)
            pairs = {**HABS_PAIRS, "eave_main_m": ("eave_height_ft", M_TO_FT)}
            for qty, (truth_key, factor) in pairs.items():
                t, value = truths.get(truth_key), d.get(qty)
                if t is None or value is None:
                    continue
                errs.setdefault((by, truth_key), []).append(
                    (house.id, (value * factor - t) / t * 100)
                )
    for (by, truth_key), values in errs.items():
        habs_rows.append(
            {
                "grown_spacings": by,
                "quantity": truth_key,
                "n": len(values),
                "abs_pct": statistics.fmean(abs(v) for _, v in values),
                "signed_pct": statistics.fmean(v for _, v in values),
                "worst_abs_pct": max(abs(v) for _, v in values),
                "per_house_pct": dict(values),
            }
        )
    return {"fairfax": fairfax_rows, "habs": habs_rows}


def grown_markdown(gr: dict[str, Any]) -> str:
    text = (
        "\n## Not built: the alpha ring grown outward (point spacings)\n\n"
        "Fairfax, moved to the pin's datum.\n\n"
        "| Grown by | IoU mean | Boundary distance mean (m) | Area error: mean abs / signed | "
        "Perimeter signed |\n|---|---|---|---|---|\n"
    )
    for r in gr["fairfax"]:
        text += (
            f"| {r['grown_spacings']:.1f} | {r['iou_mean']:.3f} | {r['dist_mean_m']:.2f} | "
            f"{r['area_abs_pct']:.1f} % / {r['area_signed_pct']:+.1f} % | "
            f"{r['perimeter_signed_pct']:+.1f} % |\n"
        )
    text += (
        "\nHABS houses standing unchanged.\n\n| Grown by | Quantity | Houses | Mean abs error | "
        "Signed | Worst |\n|---|---|---|---|---|---|\n"
    )
    for r in gr["habs"]:
        text += (
            f"| {r['grown_spacings']:.1f} | {r['quantity']} | {r['n']} | {r['abs_pct']:.1f} % | "
            f"{r['signed_pct']:+.1f} % | {r['worst_abs_pct']:.1f} % |\n"
        )
    return text


def markdown(fx: dict[str, Any], hb: dict[str, Any]) -> str:
    text = (
        "# The lidar outline through the product's code\n\n"
        f"## Shape against the county's outline ({fx['houses']} Fairfax houses)\n\n"
        f"The move applied: east {fx['shift_east_m']:+.2f} m, north {fx['shift_north_m']:+.2f} m "
        "(`basis.geo.datum.lidar_shift_m` at each house).\n\n"
        "| Setup | IoU mean / median / worst | Boundary distance mean (m) | Area error: mean "
        "abs / signed | Perimeter error: mean abs / signed | Centre offset E / N median (m) | "
        "IoU gain over today (95 %) | Houses better / worse | Seconds a house (median) | "
        "Ring is the harness's |\n|---|---|---|---|---|---|---|---|---|---|\n"
    )
    for r in fx["rows"]:
        g = r["iou_vs_today"]
        gain = "baseline" if r["setup"] == BASELINE else f"{g['mean']:+.3f} (+-{g['ci95']:.3f})"
        text += (
            f"| {r['setup']} | {r['iou_mean']:.3f} / {r['iou_median']:.3f} / "
            f"{r['iou_worst']:.3f} | {r['dist_mean_m']:.2f} | {r['area_abs_pct']:.1f} % / "
            f"{r['area_signed_pct']:+.1f} % | {r['perimeter_abs_pct']:.1f} % / "
            f"{r['perimeter_signed_pct']:+.1f} % | {r['east_median_m']:+.2f} / "
            f"{r['north_median_m']:+.2f} | {gain} | {r['better_worse'][0]} / "
            f"{r['better_worse'][1]} | {r['seconds_median']:.2f} | "
            f"{r['ring_is_the_harness_candidate']} of {r['n']} |\n"
        )
    text += (
        f"\n## Quantities against the drawings ({len(hb['houses'])} HABS houses standing "
        "unchanged)\n\n| Setup | Quantity | Houses | Mean abs error | Signed | Worst | Today | "
        "Abs error less today's (95 %) |\n|---|---|---|---|---|---|---|---|\n"
    )
    for r in hb["rows"]:
        g = r["abs_vs_today"]
        text += (
            f"| {r['setup']} | {r['quantity']} | {r['n']} | {r['abs_pct']:.1f} % | "
            f"{r['signed_pct']:+.1f} % | {r['worst_abs_pct']:.1f} % | "
            f"{r['today_abs_pct']:.1f} % | {g['mean']:+.1f} (+-{g['ci95']:.1f}) |\n"
        )
    text += (
        "\nHouses where the datum move changes the building's points: "
        f"{', '.join(hb['repicked_by_the_datum']) or 'none'}.\n"
    )
    return text


def run(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    fx = fairfax(args.fairfax, args.fairfax_truth)
    hb = habs(args.habs, args.habs_truth)
    for r in fx["rows"]:
        rec.case(
            f"fairfax/{r['GEO_LIDAR_OUTLINE']}/{r['GEO_LIDAR_DATUM']}",
            "passed" if r["ring_is_the_harness_candidate"] == r["n"] else "failed",
            detail={"iou_mean": r["iou_mean"], "dist_mean_m": r["dist_mean_m"]},
        )
    gr = grown_check(args)
    text = markdown(fx, hb) + grown_markdown(gr)
    (args.out / "outline_product.md").write_text(text, encoding="utf-8")
    (args.out / "outline_product.json").write_text(
        json.dumps({"fairfax": fx, "habs": hb, "grown": gr}, indent=1) + "\n", encoding="utf-8"
    )
    print(text)
    rec.finish({"fairfax_houses": fx["houses"], "habs_houses": len(hb["houses"])})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    data = Path(os.environ.get("BASIS_EVAL_DATA_DIR", "~/basis-eval-data")).expanduser()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--fairfax", type=Path, default=data / "site_truth/lidar")
    parser.add_argument("--fairfax-truth", type=Path, default=st.FIXTURES)
    parser.add_argument("--habs", type=Path, default=data / "measure_truth/geo")
    parser.add_argument("--habs-truth", type=Path, default=mt.FIXTURES)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
