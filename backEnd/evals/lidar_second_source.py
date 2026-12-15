"""``python -m evals.lidar_second_source``: what the second lidar source gives at addresses the
federal index has no lidar for (EVAL_REPORT 137; ``GEO_LIDAR_FALLBACK``).

Three stages over one directory, every one free (public sources, no key, no model):

``collect``
    Census block groups drawn by population (seeded) and kept where the federal index lists no
    project at the house's pin; with ``--coverage``, also the houses of a coverage run
    (:mod:`evals.lidar_coverage`) that found no federal lidar. At each, the product's 80 m area
    read through :func:`basis.geo.noaa.read_points` and cached as the coverage run caches its
    houses. A house with no survey, or no point in the area, is recorded as that.

``score``
    Each cached read through the product's own shell, re-reads and drafts with the defaults
    (:data:`evals.lidar_setups.SETUPS` ``wall height``), the size check against the footprint on
    record on. ``--readings`` adds one reader's ``fits`` / ``wrong`` / ``unclear`` per drafted
    house (JSON), tallied beside the counts and never used to score.

``positions``
    Whether the reader puts points where they are: houses of a coverage run that the federal
    tiles *do* cover and a NOAA survey also holds, read from NOAA too, and the displacement
    between the two height pictures found by correlation (:func:`displacement`). The surveys
    are in a dozen coordinate systems; this is the check that each lands on the same ground.

The footprint on record is the only reference a no-lidar house has, and it is a model's outline
of an aerial image: the overlap and the ratio say whether the two agree, not which is right.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import numpy as np
from numpy.typing import NDArray

from basis.geo import lidar, noaa, shell, structures
from basis.geo.gather import LIDAR_NO_PARCEL_HALF_M
from basis.geo.geometry import to_mercator
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_coverage as lc
from evals import lidar_setups as ls
from evals import measure_points, record
from evals.outline_points import interior_point

COMPONENT: Final = "lidar_second_source"
VERSION: Final = "v1"
SETUP: Final = "wall height"
CELL_M: Final = 1.0
REACH_CELLS: Final = 12
READINGS: Final = ("fits", "unclear", "wrong")

LonLat = tuple[float, float]


# ------------------------------------------------------------------ collect


async def read_one(
    client: PoliteClient, sub: Path, house: Mapping[str, Any], pin: LonLat, res: dict[str, Any]
) -> None:
    """The second source's read of the product's area at ``pin``, cached under ``sub``."""
    box = lidar.box_around(pin[0], pin[1], LIDAR_NO_PARCEL_HALF_M)
    lc._write(sub / "house.json", {**house, "pin": list(pin), "box_lonlat": list(box)})
    ranked = noaa.rank(noaa.load_index(), pin[0], pin[1])
    res.update(surveys=[s.id for s in ranked], survey_years=[s.year for s in ranked])
    if not ranked:
        res["outcome"] = "no_survey"
        return
    started, before = time.monotonic(), client.requests
    try:
        read = await noaa.read_points(client, pin[0], pin[1], box, max_nodes=lc.MAX_NODES)
    except SourceError as exc:
        res.update(outcome="source_failed", code=exc.code, detail=str(exc.detail)[:200])
        return
    res.update(
        lidar_seconds=round(time.monotonic() - started, 2),
        lidar_requests=client.requests - before,
    )
    if read is None:
        res["outcome"] = "no_points"
        return
    measure_points.save_points(sub, read)
    lc._write(
        sub / "points.json",
        {
            "project": read.project,
            "ept_url": read.ept_url,
            "nodes": read.nodes,
            "bytes": read.bytes,
            "skipped": list(read.skipped),
            "points": int(read.points.x.size),
            "box_lonlat": list(box),
        },
    )
    res.update(
        outcome="read",
        project=read.project,
        year=noaa.survey_year(read.project),
        nodes=read.nodes,
        bytes=read.bytes,
        points=int(read.points.x.size),
        skipped=list(read.skipped),
    )


async def run_collect(args: argparse.Namespace) -> int:
    out: Path = args.out
    houses = out / "houses"
    houses.mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        index = lc.ProjectIndex(await lidar.load_index(client))
        if args.coverage is not None:
            for old in sorted((args.coverage / "houses").iterdir()):
                was = lc._read(old / "result.json") if (old / "result.json").is_file() else {}
                done = houses / old.name / "result.json"
                if was.get("outcome") not in ("no_project", "no_points") or done.is_file():
                    continue
                done.parent.mkdir(parents=True, exist_ok=True)
                house = lc._read(old / "house.json")
                res: dict[str, Any] = {
                    "from": "coverage run",
                    "state": was.get("state"),
                    "footprint_m2": house.get("area_m2"),
                }
                kept = {k: v for k, v in house.items() if k not in ("pin", "box_lonlat")}
                await read_one(client, done.parent, kept, tuple(house["pin"]), res)
                lc._write(done, res)
                print(old.name, res["outcome"], flush=True)
        groups = lc.read_block_groups(args.block_groups)
        kept_n = 0
        for k, i in enumerate(lc.draw(groups, args.draws, args.seed)):
            if kept_n >= args.n:
                break
            group = groups[i]
            if index.ranked(group.lon, group.lat):
                continue
            done = houses / f"g{k:04d}" / "result.json"
            if done.is_file():
                kept_n += lc._read(done).get("outcome") != "federal_at_pin"
                continue
            done.parent.mkdir(parents=True, exist_ok=True)
            res = {
                "from": "gap draw",
                "draw": k,
                "geoid": group.geoid,
                "state": lc.STATES.get(group.state, group.state),
            }
            try:
                house = await lc.nearest_house(client, (group.lon, group.lat))
            except SourceError as exc:
                house = None
                res.update(outcome="house_source_failed", code=exc.code)
            if house is None:
                res.setdefault("outcome", "no_house")
            else:
                ring = [(float(p[0]), float(p[1])) for p in house["ring"]]
                pin = interior_point(ring)
                res["footprint_m2"] = house["area_m2"]
                if index.ranked(pin[0], pin[1]):
                    res["outcome"] = "federal_at_pin"
                else:
                    await read_one(client, done.parent, house, pin, res)
            lc._write(done, res)
            kept_n += res["outcome"] != "federal_at_pin"
            print(done.parent.name, res["outcome"], flush=True)
    finally:
        await client.aclose()
    rec.finish({"houses": len(list(houses.glob("*/result.json")))})
    return 0


# ------------------------------------------------------------------ score


def score_house(sub: Path) -> dict[str, Any]:
    """One cached read through the product's shell and drafts, with the defaults."""
    house, meta = lc._read(sub / "house.json"), lc._read(sub / "points.json")
    points = measure_points.load_points(sub)
    structure = {
        "source": structures.SOURCE,
        "name": structures.NAME,
        "area_m2": house.get("area_m2"),
        "outline": [list(p) for p in house["ring"]],
    }
    row = dict(
        ls.score(
            points,
            tuple(house["pin"]),
            meta["box_lonlat"],
            [ls.SETUPS[SETUP]],
            project=meta.get("project"),
            structure=structure,
        )[SETUP]
    )
    area = lidar_area_m2(meta["box_lonlat"])
    row.update(
        density_per_m2=round(points.x.size / area, 2) if area > 0 else 0.0,
        classes=sorted({int(c) for c in np.unique(points.cls)}),
    )
    return row


def lidar_area_m2(box_lonlat: Sequence[float]) -> float:
    x0, y0 = to_mercator(box_lonlat[0], box_lonlat[1])
    x1, y1 = to_mercator(box_lonlat[2], box_lonlat[3])
    k = math.cos(math.radians((box_lonlat[1] + box_lonlat[3]) / 2))
    return (x1 - x0) * (y1 - y0) * k * k


def outcome_of(result: Mapping[str, Any], row: Mapping[str, Any] | None) -> str:
    """One word for a house: what the second source came to there."""
    if row is None:
        return str(result.get("outcome"))
    if "roof" in row["labels"]:
        return "drafted"
    if row.get("shell_code"):
        return "shell refused"
    return "draft refused"


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def summarize(
    results: Mapping[str, Mapping[str, Any]],
    rows: Mapping[str, Mapping[str, Any]],
    readings: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    kept = {n: r for n, r in results.items() if r.get("outcome") != "federal_at_pin"}
    outcomes = {n: outcome_of(r, rows.get(n)) for n, r in kept.items()}
    drafted = [n for n, o in outcomes.items() if o == "drafted"]
    read = [n for n in kept if n in rows]
    doc: dict[str, Any] = {
        "houses": len(kept),
        "outcomes": dict(sorted(Counter(outcomes.values()).items())),
        "read": len(read),
        "rows": {
            label: sum(label in rows[n]["labels"] for n in read)
            for label in ("roof", "siding", "gutter")
        },
        "overlap_median": _median([rows[n]["overlap"] for n in drafted if rows[n].get("overlap")]),
        "overlap_under_half": sum((rows[n].get("overlap") or 0.0) < 0.5 for n in drafted),
        "ratio_within_20_pct": sum(
            abs((rows[n].get("size_ratio") or 0.0) - 1.0) <= 0.2 for n in drafted
        ),
        "by_state": {},
        "by_year": {},
        "seconds_median": _median([kept[n]["lidar_seconds"] for n in read]),
        "seconds_max": max((kept[n]["lidar_seconds"] for n in read), default=None),
        "bytes_median": _median([kept[n]["bytes"] for n in read]),
        "bytes_max": max((kept[n]["bytes"] for n in read), default=None),
        "density_median": _median([rows[n]["density_per_m2"] for n in read]),
        "building_class": sum(lidar.BUILDING in rows[n]["classes"] for n in read),
        "refusals": dict(
            sorted(
                Counter(
                    str(rows[n].get("shell_code") or "the draft's own checks")
                    for n in read
                    if outcomes[n] != "drafted"
                ).items()
            )
        ),
    }
    for name, result in kept.items():
        state = str(result.get("state"))
        doc["by_state"].setdefault(state, Counter())[outcomes[name]] += 1
        if name in rows:
            year = result.get("year")
            era = "undated" if year is None else "before 2012" if year < 2012 else "2012 on"
            doc["by_year"].setdefault(era, Counter())[outcomes[name]] += 1
    doc["by_state"] = {s: dict(sorted(c.items())) for s, c in sorted(doc["by_state"].items())}
    doc["by_year"] = {s: dict(sorted(c.items())) for s, c in sorted(doc["by_year"].items())}
    if readings is not None:
        doc["readings"] = {
            word: sorted(n for n in drafted if readings.get(n) == word) for word in READINGS
        }
        doc["readings"]["unread"] = sorted(n for n in drafted if readings.get(n) not in READINGS)
    return doc


def markdown(doc: Mapping[str, Any]) -> str:
    lines = [
        f"Houses with no federal lidar at the pin: {doc['houses']}.",
        "",
        "| What the second source came to | Houses |",
        "|---|---|",
    ]
    lines += [f"| {word} | {n} |" for word, n in doc["outcomes"].items()]
    lines += [
        "",
        f"Read: {doc['read']}. Rows drafted: roof {doc['rows']['roof']}, siding "
        f"{doc['rows']['siding']}, gutter {doc['rows']['gutter']}.",
        f"Drafted roofs against the footprint on record: overlap median {doc['overlap_median']}, "
        f"under 0.5 on {doc['overlap_under_half']}; area within 20 % on "
        f"{doc['ratio_within_20_pct']}.",
        f"A read: {doc['seconds_median']} s at the median (most {doc['seconds_max']}), "
        f"{doc['bytes_median']} bytes (most {doc['bytes_max']}); {doc['density_median']} points "
        f"per m2 at the median; a building class in {doc['building_class']} of {doc['read']}.",
        "",
        "| Survey flown | " + " | ".join(("drafted", "draft refused", "shell refused")) + " |",
        "|---|---|---|---|",
    ]
    for era, counts in doc["by_year"].items():
        cells = (counts.get(k, 0) for k in ("drafted", "draft refused", "shell refused"))
        lines.append(f"| {era} | " + " | ".join(str(c) for c in cells) + " |")
    if "readings" in doc:
        lines += ["", "| One reader's reading of the drafted roof | Houses |", "|---|---|"]
        lines += [f"| {word} | {len(names)} |" for word, names in doc["readings"].items()]
    return "\n".join(lines) + "\n"


def run_score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    results = {p.parent.name: lc._read(p) for p in sorted((out / "houses").glob("*/result.json"))}
    rows: dict[str, dict[str, Any]] = {}
    for name in results:
        sub = out / "houses" / name
        if not (sub / "points.npz").is_file():
            continue
        rows[name] = score_house(sub)
        drafted = "roof" in rows[name]["labels"]
        rec.case(name, "passed" if drafted else "failed", detail={"rows": rows[name]["labels"]})
        print(name, rows[name]["labels"], rows[name].get("shell_code"), flush=True)
    readings = None if args.readings is None else json.loads(args.readings.read_text())
    doc = summarize(results, rows, readings)
    lc._write(out / "second_source.json", {"summary": doc, "houses": rows})
    text = markdown(doc)
    (out / "second_source.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": doc["houses"], "read": doc["read"]})
    return 0


# ------------------------------------------------------------------ positions


def height_picture(
    points: shell.ShellPoints, pin: LonLat, box: Sequence[float], cell_m: float = CELL_M
) -> NDArray[np.float64]:
    """The highest point above the ground in each cell of the area, capped at 10 m: buildings
    and trees as one picture, rows from south to north. An empty cell is ground."""
    k = math.cos(math.radians(pin[1]))
    cx, cy = to_mercator(pin[0], pin[1])
    half = (box[2] - box[0]) * k / 2
    n = max(1, int(2 * half / cell_m))
    east, north = (points.x - cx) * k, (points.y - cy) * k
    col = np.clip(((east + half) / cell_m).astype(int), 0, n - 1)
    row = np.clip(((north + half) / cell_m).astype(int), 0, n - 1)
    low = points.z[points.cls == lidar.GROUND]
    ground = float(np.median(low)) if low.size else float(np.percentile(points.z, 5))
    top = np.full((n, n), -np.inf)
    np.maximum.at(top, (row, col), points.z - ground)
    return np.where(np.isfinite(top), np.clip(top, 0.0, 10.0), 0.0)


def displacement(
    a: NDArray[np.float64],
    b: NDArray[np.float64],
    *,
    reach: int = REACH_CELLS,
    cell_m: float = CELL_M,
) -> tuple[float, float, float, float]:
    """``(east, north, correlation there, correlation with no shift)``: how far picture ``b``
    sits from picture ``a`` in metres, by the best normalised correlation over whole-cell shifts
    up to ``reach`` and a parabola through its neighbours. A result at the reach is no result:
    the pictures do not match within it."""
    table: dict[tuple[int, int], float] = {}
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            part_a = a[max(0, -dy) : a.shape[0] - max(0, dy), max(0, -dx) : a.shape[1] - max(0, dx)]
            part_b = b[max(0, dy) : b.shape[0] - max(0, -dy), max(0, dx) : b.shape[1] - max(0, -dx)]
            da, db = part_a - part_a.mean(), part_b - part_b.mean()
            norm = math.sqrt(float((da**2).sum()) * float((db**2).sum()))
            table[(dx, dy)] = float((da * db).sum()) / norm if norm > 0 else 0.0
    (dx, dy), best = max(table.items(), key=lambda item: item[1])

    def within(before: float, after: float) -> float:
        curve = before - 2 * best + after
        return 0.0 if curve == 0 else 0.5 * (before - after) / curve

    fx = within(table.get((dx - 1, dy), best), table.get((dx + 1, dy), best))
    fy = within(table.get((dx, dy - 1), best), table.get((dx, dy + 1), best))
    return (
        round((dx + fx) * cell_m, 2),
        round((dy + fy) * cell_m, 2),
        round(best, 3),
        round(table[(0, 0)], 3),
    )


def summarize_positions(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The displacements of the houses both sources read. A pair whose pictures do not match
    (the best shift is at the reach) is counted apart, never as a displacement."""
    read = [r for r in rows if r.get("outcome") == "read"]
    edge = REACH_CELLS * CELL_M - 0.5
    matched = [r for r in read if max(abs(r["east_m"]), abs(r["north_m"])) < edge]
    off = [math.hypot(r["east_m"], r["north_m"]) for r in matched]
    return {
        "houses": len(rows),
        "read_from_both": len(read),
        "no_match": sorted(r["house"] for r in read if r not in matched),
        "systems": sorted({str(r.get("horizontal")) for r in matched}),
        "surveys": len({str(r.get("noaa")) for r in matched}),
        "displacement_median_m": _median(off),
        "displacement_max_m": round(max(off), 2) if off else None,
        "within_half_m": sum(d <= 0.5 for d in off),
        "within_one_m": sum(d <= 1.0 for d in off),
        "east_median_m": _median([r["east_m"] for r in matched]),
        "north_median_m": _median([r["north_m"] for r in matched]),
    }


async def run_positions(args: argparse.Namespace) -> int:
    out: Path = args.out
    (out / "houses").mkdir(parents=True, exist_ok=True)
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    client = PoliteClient(host_interval_s=args.interval_s)
    index = noaa.load_index()
    per_survey: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    try:
        for old in sorted((args.coverage / "houses").iterdir()):
            if len(rows) >= args.n:
                break
            if not (old / "points.npz").is_file() or not (old / "points.json").is_file():
                continue
            house, meta = lc._read(old / "house.json"), lc._read(old / "points.json")
            pin = (float(house["pin"][0]), float(house["pin"][1]))
            ranked = noaa.rank(index, pin[0], pin[1])
            if not ranked or (ranked[0].year or 0) < args.since or per_survey[ranked[0].id] >= 2:
                continue
            per_survey[ranked[0].id] += 1
            box_lonlat = tuple(meta["box_lonlat"])
            sub = out / "houses" / old.name
            sub.mkdir(parents=True, exist_ok=True)
            row: dict[str, Any] = {"house": old.name, "federal": meta.get("project")}
            try:
                if (sub / "points.npz").is_file():
                    theirs, about = measure_points.load_points(sub), lc._read(sub / "points.json")
                else:
                    read = await noaa.read_points(
                        client, pin[0], pin[1], box_lonlat, max_nodes=lc.MAX_NODES
                    )
                    if read is None:
                        rows.append({**row, "outcome": "no_points"})
                        continue
                    measure_points.save_points(sub, read)
                    about = {"project": read.project, "ept_url": read.ept_url}
                    lc._write(sub / "points.json", {**about, "box_lonlat": list(box_lonlat)})
                    theirs = read.points
                srs = (await client.get(about["ept_url"])).json().get("srs") or {}
            except SourceError as exc:
                rows.append({**row, "outcome": "source_failed", "detail": str(exc.detail)[:160]})
                continue
            ours = measure_points.load_points(old)
            box = lc.mercator_box(box_lonlat)
            east, north, at, zero = displacement(
                height_picture(ours, pin, box), height_picture(theirs, pin, box)
            )
            row.update(
                outcome="read",
                noaa=about["project"],
                horizontal=srs.get("horizontal"),
                east_m=east,
                north_m=north,
                correlation=at,
                correlation_no_shift=zero,
            )
            rows.append(row)
            rec.case(old.name, "passed", detail={"east_m": east, "north_m": north})
            print(old.name, row["horizontal"], east, north, at, flush=True)
    finally:
        await client.aclose()
    doc = summarize_positions(rows)
    lc._write(out / "positions.json", {"summary": doc, "houses": rows})
    print(json.dumps(doc, indent=1))
    rec.finish({"houses": len(rows)})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evals.lidar_second_source", description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("--out", type=Path, required=True)
    collect.add_argument("--n", type=int, default=64)
    collect.add_argument("--draws", type=int, default=4000)
    collect.add_argument("--seed", type=int, default=137)
    collect.add_argument("--interval-s", type=float, default=0.5, dest="interval_s")
    collect.add_argument("--block-groups", type=Path, required=True, dest="block_groups")
    collect.add_argument("--coverage", type=Path)
    score = sub.add_parser("score")
    score.add_argument("--out", type=Path, required=True)
    score.add_argument("--readings", type=Path)
    positions = sub.add_parser("positions")
    positions.add_argument("--out", type=Path, required=True)
    positions.add_argument("--coverage", type=Path, required=True)
    positions.add_argument("--n", type=int, default=24)
    positions.add_argument("--since", type=int, default=2008)
    positions.add_argument("--interval-s", type=float, default=0.5, dest="interval_s")
    args = parser.parse_args(argv)
    if getattr(args, "n", 1) < 1:
        parser.error("--n must be positive")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "collect":
        return asyncio.run(run_collect(args))
    if args.stage == "positions":
        return asyncio.run(run_positions(args))
    return run_score(args)


if __name__ == "__main__":
    sys.exit(main())
