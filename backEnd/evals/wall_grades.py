"""A wall's own height: the lidar's main eave above the ground at that side of the building,
against the building's one height (EVAL_REPORT 153). No paid call, no network.

The lidar shell gives a building one wall height: its main eave above the median ground 2 to
15 m around it. A wall photo sized by that height (section 152), or a street picture's wall
(section 145), is one wall, and on a sloping lot one wall's ground is not the building's.
:func:`basis.geo.shell.side_grades` reads the ground beside each side. This harness scores a
side's own height three ways, each beside today's:

* ``drawn``: the transcribed facades of section 109 (the drawing's grade-to-eave height of one
  wall), on the houses with stored lidar. Level lots: the check that a side's own ground does
  not make a good height worse.
* ``street``: the walls a street panorama measured in section 145, by the methods that use no
  lidar ground (the depth map's own foot of the wall, else a labelled foot). The only walls on
  sloping lots with a height from another sensor.
* ``population``: the houses of section 130, how far each side's ground is from the
  building's, how many sides have no ground to read, and what summing the siding wall by wall
  would change.

Setups, by name: ``building`` (today: one height), ``side`` (every side its own ground),
``rule`` (a side its own ground where it is :data:`basis.geo.facade.SIDE_GRADE_MIN_M` or more
from the building's, else the building's: what ``GEO_SHELL_SIDE_GRADES=read`` serves), and
``side`` again over nearer strips (:data:`STRIPS`).

Usage (from ``backEnd/``)::

    uv run python -m evals.wall_grades --out "$RUN" \\
        --street "$BASIS_EVAL_DATA_DIR/verification/street_measure/v1/measure_2026-12-15/run1" \\
        --captures "$BASIS_EVAL_DATA_DIR/work/street_measure/captures" \\
        --coverage "$BASIS_EVAL_DATA_DIR/lidar_coverage/lidar_coverage_2026-12-14/houses"
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.geo import datum, shell
from basis.geo import facade as fc
from evals import lidar_coverage as lc
from evals import measure_eval, record
from evals import measure_facade_truth as ft
from evals import measure_facades as mf
from evals import measure_truth as mt
from evals.measure_points import load_points

COMPONENT: Final = "wall_grades"
VERSION: Final = "v1"
M_FT: Final = 3.280839895
#: The strip of ground beside a side, metres outside the roof outline: the product's first.
STRIPS: Final[tuple[tuple[float, float], ...]] = (shell.SIDE_GRADE_STRIP_M, (0.5, 3.0), (0.5, 5.0))
#: The least distance a side's ground is from the building's before the side has its own
#: height: the product's, and the others it is compared with.
THRESHOLDS_M: Final = (0.0, 0.25, fc.SIDE_GRADE_MIN_M, 0.75, 1.0)
#: Section 145's methods that use no lidar ground, the first a house has: the street
#: height's distance source and its vertical reference.
STREET_METHODS: Final = ("depth / depth foot", "roof / depth foot", "depth / foot", "roof / foot")
LEVELS_M: Final = (0.25, 0.5, 1.0, 2.0)
#: A street wall is left out of the scores, and shown with the reason, when it does not ask
#: the question of the ground: the wall seen stands under another eave than the main one (its
#: own lidar eave this far from the main eave), or section 145 found the outline is not the
#: home the picture shows.
OTHER_EAVE_PCT: Final = 10.0
#: The product's strip with the ground beyond a corner left out (``corners="skip"``), scored
#: beside the product's own (a corner's ground split between its two sides).
CORNERS_SKIPPED: Final = "corners left out"
NOT_THE_HOME_SEEN: Final[Mapping[str, str]] = {
    "h004": "the outline sits 10 m in front of the home the picture shows (section 145.5)",
}


def strip_name(strip: tuple[float, float]) -> str:
    return f"{strip[0]:g} to {strip[1]:g} m"


def nearest_side(
    sides: Sequence[tuple[str, float, float, int]], azimuth_deg: float
) -> tuple[str, float] | None:
    """The outline side whose outward normal is nearest a compass bearing."""
    if not sides:
        return None
    name, az, _, _ = min(sides, key=lambda s: abs((s[1] - azimuth_deg + 180.0) % 360.0 - 180.0))
    return name, az


def read_house(
    points: shell.ShellPoints,
    lon: float,
    lat: float,
    box: Sequence[float],
    *,
    shift_m: tuple[float, float] = (0.0, 0.0),
) -> dict[str, Any] | None:
    """One building's shell under the product's settings and each side's ground over every
    strip. ``None``: no shell, no main eave or no walls."""
    s = shell.derive(points, lon, lat, box, shift_m=shift_m, **measure_eval.PRODUCT_DERIVE)
    if s.eave_main_m is None or len(s.wall_outline_m) < 3 or s.ground_elevation_m is None:
        return None
    sides = fc.sides(list(s.wall_outline_m))
    named = [(name, az) for name, az, _, _ in sides]
    started = time.perf_counter()
    by_strip = {
        strip_name(strip): {
            g.side: {"grade_m": g.grade_m, "points": g.points}
            for g in shell.side_grades(points, lon, lat, s, named, strip_m=strip)
        }
        for strip in STRIPS
    }
    by_strip[CORNERS_SKIPPED] = {
        g.side: {"grade_m": g.grade_m, "points": g.points}
        for g in shell.side_grades(points, lon, lat, s, named, corners="skip")
    }
    return {
        "eave_main_m": s.eave_main_m,
        "ground_m": s.ground_elevation_m,
        "perimeter_m": shell.ring_perimeter(list(s.wall_outline_m)),
        "code": s.code,
        "sides": [{"side": n, "azimuth_deg": a, "width_m": w} for n, a, w, _ in sides],
        "grades": by_strip,
        "seconds": (time.perf_counter() - started) / len(STRIPS),
    }


def heights(house: Mapping[str, Any], side: str) -> dict[str, float | None]:
    """One side's wall height under every setup, metres."""
    eave = float(house["eave_main_m"])
    first = strip_name(STRIPS[0])
    grade = house["grades"][first].get(side, {}).get("grade_m")
    out: dict[str, float | None] = {
        "building": eave,
        "side": None if grade is None else eave - grade,
        "rule": fc.side_height_m(eave, grade),
    }
    for limit in THRESHOLDS_M:
        if limit not in (0.0, fc.SIDE_GRADE_MIN_M):
            out[f"rule at {limit:g} m"] = (
                eave if grade is None or abs(grade) < limit else eave - grade
            )
    for name in [*(strip_name(strip) for strip in STRIPS[1:]), CORNERS_SKIPPED]:
        g = house["grades"][name].get(side, {}).get("grade_m")
        out[f"side, {name}"] = None if g is None else eave - g
        out[f"rule, {name}"] = fc.side_height_m(eave, g)
    return out


def pct(value: float | None, truth: float) -> float | None:
    return None if value is None else 100.0 * (value - truth) / truth


def not_scored(score: Mapping[str, Any], eave_main_m: float) -> str | None:
    """Why a street wall is not a test of the ground (module constants), or ``None``."""
    if score.get("house") in NOT_THE_HOME_SEEN:
        return NOT_THE_HOME_SEEN[str(score["house"])]
    own = score.get("lidar_m")
    if own is not None and abs(100.0 * (float(own) - eave_main_m) / eave_main_m) > OTHER_EAVE_PCT:
        return (
            f"the wall seen is under another eave ({float(own):.2f} m) than the main one "
            f"({eave_main_m:.2f} m)"
        )
    return None


def table(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each setup's error over the rows that have it (``pct``: setup name to signed %)."""
    rows = [r for r in rows if not r.get("not_scored")]
    names = list(dict.fromkeys(k for r in rows for k in r["pct"]))
    out = []
    for name in names:
        got = [r["pct"][name] for r in rows if r["pct"].get(name) is not None]
        if not got:
            continue
        out.append(
            {
                "setup": name,
                "n": len(got),
                "mean_pct": statistics.fmean(got),
                "mean_abs_pct": statistics.fmean(abs(v) for v in got),
                "worst_pct": max(got, key=abs),
                "within_5": sum(1 for v in got if abs(v) <= 5.0),
            }
        )
    return out


# ------------------------------------------------------------------ the three sets


def drawn_rows(points_dir: Path, truth_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The transcribed facades on houses with stored points: the drawn grade-to-eave height of
    that wall against the side's height under every setup."""
    known = {h.id: h for h in mt.load_all()}
    houses: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for f in ft.load_all(truth_dir):
        if f.house not in houses:
            got = measure_eval.house_points(points_dir, f.house)
            h = known.get(f.house)
            houses[f.house] = (
                None
                if got is None or h is None
                else read_house(
                    got[0],
                    h.location.lon,
                    h.location.lat,
                    measure_eval.mercator_box(got[1]["box_lonlat"]),
                )
            )
        house = houses[f.house]
        if house is None or f.side not in {s["side"] for s in house["sides"]}:
            continue
        truth_m = f.eave.ft / M_FT
        got_m = heights(house, f.side)
        first = house["grades"][strip_name(STRIPS[0])][f.side]
        rows.append(
            {
                "wall": f.id,
                "house": f.house,
                "side": f.side,
                "truth_m": truth_m,
                "truth_how": f"drawn ({f.eave.how})",
                "grade_m": first["grade_m"],
                "points": first["points"],
                "heights_m": got_m,
                "pct": {k: pct(v, truth_m) for k, v in got_m.items()},
            }
        )
    return rows, {k: v for k, v in houses.items() if v is not None}


def street_rows(
    run: Path, captures: Path, coverage: Path, points_dir: Path
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The walls of a ``street_measure`` run that have a street height from a method using no
    lidar ground: that height against the facing side's height under every setup."""
    scores = {r["house"]: r for r in json.loads((run / "scores.json").read_text())}
    houses: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    for folder in sorted(p for p in run.iterdir() if (p / "case.json").is_file()):
        case = json.loads((folder / "case.json").read_text())
        name = case["house"]
        methods = (scores.get(name) or {}).get("methods") or {}
        how = next((m for m in STREET_METHODS if methods.get(m) is not None), None)
        result = captures / name / "result.json"
        base = next(
            (b for b in (coverage, points_dir) if (b / name / "points.npz").is_file()), None
        )
        if how is None or "seen" not in case or not result.is_file() or base is None:
            continue
        pin = json.loads(result.read_text())
        lat, lon = float(pin["lat"]), float(pin["lon"])
        box = json.loads((base / name / "points.json").read_text())["box_lonlat"]
        house = read_house(
            load_points(base / name),
            lon,
            lat,
            lc.mercator_box(box),
            shift_m=datum.lidar_shift_m(lat, lon),
        )
        if house is None:
            continue
        houses[name] = house
        side = nearest_side(
            [(s["side"], s["azimuth_deg"], s["width_m"], 0) for s in house["sides"]],
            float(case["seen"]["facing_deg"]),
        )
        if side is None:
            continue
        truth_m = float(methods[how])
        got_m = heights(house, side[0])
        first = house["grades"][strip_name(STRIPS[0])][side[0]]
        rows.append(
            {
                "wall": f"{name}-{side[0]}",
                "house": name,
                "side": side[0],
                "truth_m": truth_m,
                "truth_how": f"street ({how})",
                "not_scored": not_scored(scores[name], float(house["eave_main_m"])),
                "grade_m": first["grade_m"],
                "points": first["points"],
                "heights_m": got_m,
                "pct": {k: pct(v, truth_m) for k, v in got_m.items()},
            }
        )
    return rows, houses


def population(coverage: Path, limit: int | None = None) -> dict[str, Any]:
    """Every stored house of a coverage run: each side's ground against the building's."""
    houses: dict[str, Any] = {}
    for folder in sorted(p for p in coverage.iterdir() if (p / "points.npz").is_file()):
        if limit is not None and len(houses) >= limit:
            break
        house = json.loads((folder / "house.json").read_text())
        meta = json.loads((folder / "points.json").read_text())
        lon, lat = float(house["pin"][0]), float(house["pin"][1])
        got = read_house(
            load_points(folder),
            lon,
            lat,
            lc.mercator_box(meta["box_lonlat"]),
            shift_m=datum.lidar_shift_m(lat, lon),
        )
        if got is not None:
            houses[folder.name] = got
    return {"houses": houses, "summary": population_summary(houses)}


def population_summary(houses: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    first = strip_name(STRIPS[0])
    sides = [
        (name, s["width_m"], h["grades"][first][s["side"]], float(h["eave_main_m"]))
        for name, h in houses.items()
        for s in h["sides"]
    ]
    read = [(n, w, g["grade_m"], e) for n, w, g, e in sides if g["grade_m"] is not None]
    sizes = sorted(abs(g) for _, _, g, _ in read)
    total: dict[str, float] = {}
    for name, h in houses.items():
        # The siding summed side by side at each side's own height (the rule), against today's
        # one height: each side weighted by its width.
        widths = [s["width_m"] for s in h["sides"]]
        if not widths or sum(widths) <= 0:
            continue
        eave = float(h["eave_main_m"])
        more = [
            fc.side_height_m(eave, h["grades"][first][s["side"]]["grade_m"]) - eave
            for s in h["sides"]
        ]
        total[name] = (
            100.0 * sum(w * v for w, v in zip(widths, more, strict=True)) / sum(widths) / eave
        )
    changed = [v for v in total.values() if v != 0.0]
    return {
        "houses": len(houses),
        "sides": len(sides),
        "sides_no_ground": len(sides) - len(read),
        "by_strip": {
            name: {
                "sides_no_ground": sum(
                    1
                    for h in houses.values()
                    for s in h["sides"]
                    if h["grades"][name][s["side"]]["grade_m"] is None
                ),
                "points_median": statistics.median(
                    h["grades"][name][s["side"]]["points"]
                    for h in houses.values()
                    for s in h["sides"]
                )
                if sides
                else None,
                "sides_over_rule": sum(
                    1
                    for h in houses.values()
                    for s in h["sides"]
                    if abs(h["grades"][name][s["side"]]["grade_m"] or 0.0) >= fc.SIDE_GRADE_MIN_M
                ),
            }
            for name in [*(strip_name(strip) for strip in STRIPS), CORNERS_SKIPPED]
        },
        "points_median": statistics.median(g["points"] for _, _, g, _ in sides) if sides else None,
        "size_median_m": statistics.median(sizes) if sizes else None,
        "size_p90_m": sizes[int(0.9 * (len(sizes) - 1))] if sizes else None,
        "size_largest_m": sizes[-1] if sizes else None,
        "sides_over": {f"{lv:g}": sum(1 for v in sizes if v >= lv) for lv in LEVELS_M},
        "houses_with_a_side_over": {
            f"{lv:g}": len({n for n, _, g, _ in read if abs(g) >= lv}) for lv in LEVELS_M
        },
        "height_change_pct_at_rule": sorted(
            round(100.0 * -g / e, 1) for _, _, g, e in read if abs(g) >= fc.SIDE_GRADE_MIN_M
        ),
        "siding_by_side": {
            "houses_changed": len(changed),
            "mean_pct": statistics.fmean(total.values()) if total else None,
            "mean_abs_pct_of_changed": statistics.fmean(abs(v) for v in changed)
            if changed
            else None,
            "largest_pct": max(total.values(), key=abs) if total else None,
        },
        "seconds_median": statistics.median(h["seconds"] for h in houses.values())
        if houses
        else None,
        "seconds_max": max((h["seconds"] for h in houses.values()), default=None),
    }


# ------------------------------------------------------------------ the report


def _f(value: float | None, digits: int = 2) -> str:
    if value is None:
        return ""
    text = f"{value:+.{digits}f}"
    return text.replace("-0." + "0" * digits, "0." + "0" * digits).replace(
        "+0." + "0" * digits, "0." + "0" * digits
    )


def _setup_table(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [
        "| Setup | Walls | Mean error % | Mean absolute error % | Worst % | Within 5 % |",
        "|---|---|---|---|---|---|",
    ]
    for t in table(rows):
        lines.append(
            f"| {t['setup']} | {t['n']} | {_f(t['mean_pct'], 1)} | {t['mean_abs_pct']:.1f} | "
            f"{_f(t['worst_pct'], 1)} | {t['within_5']} |"
        )
    return lines


def _wall_table(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = [
        "| Wall | Truth m | From | Side's ground against the building's, m | Ground points | "
        "Building's height (today) | Side's own | The rule |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        h, p = r["heights_m"], r["pct"]

        def cell(key: str, h: Mapping[str, Any] = h, p: Mapping[str, Any] = p) -> str:
            return "" if h.get(key) is None else f"{h[key]:.2f} ({_f(p[key], 1)} %)"

        lines.append(
            f"| {r['wall']} | {r['truth_m']:.2f} | {r['truth_how']} | {_f(r['grade_m'])} | "
            f"{r['points']} | {cell('building')} | {cell('side')} | {cell('rule')} |"
        )
    left = [r for r in rows if r.get("not_scored")]
    if left:
        lines += ["", "Shown and not scored:", ""]
        lines += [f"- {r['wall']}: {r['not_scored']}." for r in left]
    return lines


def markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        "# A wall's own height: the lidar eave above the ground at that side",
        "",
        "Setups: **building** is today (one height a building: the main eave above the median "
        "ground 2 to 15 m around it); **side** gives every side the eave above its own ground "
        f"(ground points {strip_name(STRIPS[0])} outside the roof outline); **rule** gives a "
        f"side its own only where its ground is {fc.SIDE_GRADE_MIN_M:g} m or more from the "
        "building's (`GEO_SHELL_SIDE_GRADES=read`). Error is the setup less the truth, as a "
        "share of the truth. No model, no network, $0.",
        "",
    ]
    for key, title in (
        ("drawn", "Drawn walls (the drawing's grade-to-eave height of that wall)"),
        ("street", "Street-measured walls (section 145's heights that use no lidar ground)"),
    ):
        rows = doc.get(key) or []
        lines += [f"## {title}", ""]
        if not rows:
            lines += ["None.", ""]
            continue
        lines += [*_setup_table(rows), "", *_wall_table(rows), ""]
    both = [*(doc.get("drawn") or []), *(doc.get("street") or [])]
    if both:
        lines += ["## Both sets together", "", *_setup_table(both), ""]
    pop = (doc.get("population") or {}).get("summary")
    if pop:
        over, any_over = pop["sides_over"], pop["houses_with_a_side_over"]
        sid = pop["siding_by_side"]
        lines += [
            "## The population's houses",
            "",
            f"{pop['houses']} houses with a shell, {pop['sides']} sides; "
            f"{pop['sides_no_ground']} sides with no ground to read; ground points a side, "
            f"median {pop['points_median']:g}. One house's sides: {pop['seconds_median']:.3f} s "
            f"at the median, {pop['seconds_max']:.3f} s at the most.",
            "",
            "| A side's ground against the building's | Sides | Houses with such a side |",
            "|---|---|---|",
            f"| Median of the size / 90th percentile / largest | {pop['size_median_m']:.2f} / "
            f"{pop['size_p90_m']:.2f} / {pop['size_largest_m']:.2f} m | |",
        ]
        lines += [f"| {lv} m or more | {over[lv]} | {any_over[lv]} |" for lv in over]
        lines += [
            "",
            "| Ground beside a side | Sides with no ground to read | Ground points a side, "
            "median | Sides over the rule's line |",
            "|---|---|---|---|",
            *(
                f"| {name} | {v['sides_no_ground']} | {v['points_median']:g} | "
                f"{v['sides_over_rule']} |"
                for name, v in pop["by_strip"].items()
            ),
        ]
        lines += [
            "",
            "The siding summed side by side under the rule, against today's one height: "
            f"{sid['houses_changed']} houses change, by {sid['mean_abs_pct_of_changed']:.1f} % "
            f"at the mean and {abs(sid['largest_pct']):.1f} % at the most; over all the houses "
            f"the siding moves {_f(sid['mean_pct'])} % (up and down cancel).",
            "",
        ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the run


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    root = mf.data_root() / "measure_truth"
    parser.add_argument("--out", type=Path, required=True, help="a new folder for the record")
    parser.add_argument("--truth", type=Path, default=ft.FIXTURES)
    parser.add_argument("--points", type=Path, default=root / "geo", help="stored HABS points")
    parser.add_argument("--street", type=Path, help="a street_measure run (scores.json, cases)")
    parser.add_argument("--captures", type=Path, help="the street captures (each result.json)")
    parser.add_argument("--coverage", type=Path, help="a coverage run's houses (stored points)")
    parser.add_argument("--limit", type=int, help="the first houses of the coverage run only")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    for path in sorted(args.truth.glob("*.json")):
        rec.dataset(path, name=f"measure_facades/{path.stem}")
    drawn, drawn_houses = drawn_rows(args.points, args.truth)
    street: list[dict[str, Any]] = []
    street_houses: dict[str, Any] = {}
    if args.street is not None and args.captures is not None:
        rec.input("street_scores", args.street / "scores.json")
        street, street_houses = street_rows(
            args.street, args.captures, args.coverage or args.points, args.points
        )
    for r in [*drawn, *street]:
        if not r.get("not_scored"):
            rec.case(r["wall"], "passed", detail={"truth": r["truth_how"], "pct": r["pct"]})
    doc: dict[str, Any] = {
        "strips_m": [list(s) for s in STRIPS],
        "min_m": fc.SIDE_GRADE_MIN_M,
        "drawn": drawn,
        "street": street,
        "tables": {
            "drawn": table(drawn),
            "street": table(street),
            "both": table([*drawn, *street]),
        },
        "houses": {**drawn_houses, **street_houses},
    }
    if args.coverage is not None:
        doc["population"] = population(args.coverage, args.limit)
    (args.out / "wall_grades.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (args.out / "wall_grades.md").write_text(markdown(doc), encoding="utf-8")
    print(f"{len(drawn)} drawn walls, {len(street)} street walls: {args.out / 'wall_grades.md'}")
    rec.finish({"drawn": len(drawn), "street": len(street)})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
