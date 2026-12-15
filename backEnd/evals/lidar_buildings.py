"""Buildings that are not houses, under the two areas of lidar the gather can read
(EVAL_REPORT 136).

Section 130's 199 addresses were dwellings. A cost segregation study is as often a shop, a
warehouse, a school or an office, and the gather read an 80 m square round the pin where no
parcel source has the lot: a building wider than that was cut at the square's edge and refused.
``GEO_LIDAR_AREA=footprint`` grows the area to hold the building footprint on record. This
harness measures both on the same buildings.

**collect** draws population-weighted census block groups (section 130's draw, another seed) and
takes, at each, the nearest building in USA Structures whose occupancy class is commercial,
industrial, education, government or assembly and whose footprint is at least ``--min-m2``. Its
lidar is read once over the larger of the two areas (:func:`areas`: the product's own
:func:`basis.geo.gather.widen_to_footprint`) through the product's reader, with no tile limit,
and cached in the coverage run's layout. The pin is a point inside the footprint.

**score** derives each cached building twice with the product's code and its defaults: from the
points inside the 80 m square (``fixed``; the tiles are read whole, so cropping the larger read
gives the smaller one's points) and from the whole area (``footprint``), each through
:func:`basis.geo.shell.derive`, the wall height's re-reads and
:func:`basis.domain.measure_drafts.exterior_drafts` with the size check on. A building whose
larger area is more tiles than ``GEO_LIDAR_MAX_NODES`` is, as in the gather, read as before.
Recorded per building and read: which rows are drafted and why not, the drafted roof's plan area
against the footprint's and their overlap, the tiles, bytes and seconds of the read, and the
CPU seconds of the shell and of the nine re-reads.

There is no measured truth for these buildings. The footprint on record sized the area and is
what the roof is compared with, so the comparison says the lidar roof and the footprint agree,
not that either is right; pictures of the points are read for that (the section says how many).

    uv run python -m evals.lidar_buildings collect --out RUN --n 60 --min-m2 300 --seed 136
    uv run python -m evals.lidar_buildings score --out RUN

Free: public sources, no key, no model call."""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.domain import measure_drafts as md
from basis.geo import gather, lidar, shell, structures
from basis.geo.geometry import ellipsoid_area_m2
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_coverage as lc
from evals import measure_points, record
from evals import site_truth as st
from evals.outline_points import interior_point

COMPONENT: Final = "lidar_buildings"
VERSION: Final = "v1"
KINDS: Final = ("Commercial", "Industrial", "Education", "Government", "Assembly")
RADII_M: Final = (400, 1600, 6400, 25000)
#: The product's defaults since sections 131 to 135.
DERIVE: Final[dict[str, Any]] = {"pieces": "one", "old_classes": "read"}
READS: Final = shell.REREADS
LonLat = tuple[float, float]
Box = tuple[float, float, float, float]


# ------------------------------------------------------------------ collect


def pick(features: Iterable[Mapping[str, Any]], at: LonLat, min_m2: float) -> dict[str, Any] | None:
    """The footprint of at least ``min_m2`` whose centre is nearest ``at``, with the layer's
    attributes; ``None`` when there is none."""
    best: tuple[float, dict[str, Any]] | None = None
    for feature in features:
        props = feature.get("properties") or {}
        for ring in lc.outer_rings(feature.get("geometry")):
            area = ellipsoid_area_m2([ring])
            if area < min_m2:
                continue
            distance = lc.ground_m(at, st.centroid(ring))
            if best is None or distance < best[0]:
                best = (
                    distance,
                    {
                        "ring": [list(p) for p in ring],
                        "area_m2": round(area, 1),
                        "distance_m": round(distance, 1),
                        "class": props.get("OCC_CLS"),
                        "occupancy": props.get("PRIM_OCC"),
                        "height_m": props.get("HEIGHT"),
                        "footprint_source": props.get("SOURCE"),
                        "image_date": props.get("IMAGE_DATE"),
                    },
                )
    return None if best is None else best[1]


def areas(pin: LonLat, ring: Sequence[Sequence[float]]) -> tuple[Box, Box]:
    """``(fixed, footprint)``: the gather's 80 m square at the pin, and the area it reads with
    ``GEO_LIDAR_AREA=footprint`` (the same function)."""
    fixed = lidar.box_around(pin[0], pin[1], gather.LIDAR_NO_PARCEL_HALF_M)
    return fixed, gather.widen_to_footprint(pin, fixed, ring)


async def near(
    client: PoliteClient, at: LonLat, radius_m: float, min_m2: float
) -> list[dict[str, Any]]:
    kinds = ",".join(f"'{k}'" for k in KINDS)
    params: dict[str, str | int | float] = {
        "geometry": f"{at[0]},{at[1]}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "distance": str(radius_m),
        "units": "esriSRUnit_Meter",
        "outFields": lc.STRUCTURES_FIELDS,
        "outSR": "4326",
        "f": "geojson",
        "where": f"OCC_CLS IN ({kinds}) AND SQMETERS >= {int(min_m2)}",
    }
    data = (await client.get(lc.STRUCTURES_URL, params)).json()
    features = data.get("features") if isinstance(data, dict) else None
    return [f for f in (features or []) if isinstance(f, dict)]


async def collect_one(
    client: PoliteClient, index: lc.ProjectIndex, centre: LonLat, sub: Path, min_m2: float
) -> dict[str, Any]:
    found = None
    for radius in RADII_M:
        found = pick(await near(client, centre, radius, min_m2), centre, min_m2)
        if found is not None:
            found["radius_m"] = radius
            break
    if found is None:
        return {"outcome": "no_building"}
    ring = [(float(p[0]), float(p[1])) for p in found["ring"]]
    pin = interior_point(ring)
    fixed, wide = areas(pin, ring)
    lc._write(
        sub / "house.json",
        {**found, "pin": list(pin), "box_lonlat": list(wide), "box_fixed_lonlat": list(fixed)},
    )
    res: dict[str, Any] = {
        "cls": found["class"],
        "occupancy": found["occupancy"],
        "footprint_m2": found["area_m2"],
        "projects": len(index.ranked(pin[0], pin[1])),
    }
    started, before = time.monotonic(), client.requests
    read = await shell.read_points(client, pin[0], pin[1], wide, max_nodes=1000)
    res["lidar_seconds"] = round(time.monotonic() - started, 2)
    res["lidar_requests"] = client.requests - before
    if read is None:
        res["outcome"] = "no_points" if res["projects"] else "no_project"
        return res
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
            "box_lonlat": list(wide),
        },
    )
    res.update(
        outcome="read",
        project=read.project,
        nodes=read.nodes,
        bytes=read.bytes,
        points=int(read.points.x.size),
    )
    return res


async def run_collect(args: argparse.Namespace) -> int:
    out: Path = args.out
    groups = lc.read_block_groups(args.block_groups)
    picks = lc.draw(groups, args.n, args.seed)
    (out / "houses").mkdir(parents=True, exist_ok=True)
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        index = lc.ProjectIndex(await lidar.load_index(client))
        for k, i in enumerate(picks):
            sub = out / "houses" / f"b{k:03d}"
            done = sub / "result.json"
            if done.is_file():
                continue
            sub.mkdir(parents=True, exist_ok=True)
            group = groups[i]
            res: dict[str, Any] = {
                "draw": k,
                "geoid": group.geoid,
                "state": lc.STATES.get(group.state, group.state),
            }
            try:
                res.update(
                    await collect_one(client, index, (group.lon, group.lat), sub, args.min_m2)
                )
            except SourceError as exc:
                res.update(outcome="source_failed", code=exc.code, detail=str(exc.detail)[:200])
            lc._write(done, res)
            print(f"b{k:03d} {res.get('state')} {res.get('outcome')} {res.get('cls')}", flush=True)
    finally:
        await client.aclose()
    return 0


# ------------------------------------------------------------------ score


def crop(points: shell.ShellPoints, box_lonlat: Sequence[float]) -> shell.ShellPoints:
    """The points inside the box: what a read of that area returns (whole tiles are read and
    cut to the area, so the larger read holds the smaller one's points)."""
    x0, y0, x1, y1 = lc.mercator_box(box_lonlat)
    keep = (points.x >= x0) & (points.x <= x1) & (points.y >= y0) & (points.y <= y1)
    return shell.ShellPoints(
        points.x[keep],
        points.y[keep],
        points.z[keep],
        points.cls[keep],
        points.return_number[keep],
        points.number_of_returns[keep],
        points.project,
    )


def score_read(
    points: shell.ShellPoints,
    pin: LonLat,
    box_lonlat: Sequence[float],
    structure: Mapping[str, Any],
    *,
    reads: int = READS,
) -> dict[str, Any]:
    """One building from one area's points, through the product's code with its defaults."""
    box = lc.mercator_box(box_lonlat)
    started = time.process_time()
    drafted = shell.derive(points, pin[0], pin[1], box, **DERIVE)
    cpu = time.process_time() - started
    stored = shell.as_record(drafted)
    cpu_rereads: float | None = None
    if reads > 1 and drafted.eave_main_m is not None:
        started = time.process_time()
        again = shell.reread_wall_height(points, pin[0], pin[1], box, reads=reads, **DERIVE)
        cpu_rereads = time.process_time() - started
        stored["wall_height"] = shell.wall_height_record(again)
    source = md.ShellSource("buildings", points.project, None, stored, structure)
    drafts, skipped = md.exterior_drafts(
        source, {}, {}, cut_roof="refuse", size_check="refuse", wall_height="reread"
    )
    labels = [label for label in lc.LABELS if label in drafts]
    row: dict[str, Any] = {
        "points": int(points.x.size),
        "labels": labels,
        "skipped": {label: skipped[label] for label in lc.LABELS if label in skipped},
        "shell_code": drafted.code,
        "reaches_box_edge": drafted.reaches_box_edge,
        "roof_plan_m2": drafted.roof_plan_m2,
        "perimeter_m": drafted.perimeter_m,
        "eave_main_m": drafted.eave_main_m,
        "planes": len(drafted.planes),
        "cpu_s": round(cpu, 2),
        "cpu_rereads_s": None if cpu_rereads is None else round(cpu_rereads, 2),
        "roof_outline": [list(p) for p in drafted.roof_outline_lonlat],
    }
    if "wall_height" in stored:
        row["wall_height"] = stored["wall_height"]
    verdict = md.size_verdict(stored, structure)
    if verdict is not None:
        row["size_ratio"] = float(verdict.ratio)
    ring = structure.get("outline")
    if len(drafted.roof_outline_lonlat) >= 3 and isinstance(ring, list) and len(ring) >= 3:
        row["overlap"] = round(lc._overlap(drafted.roof_outline_lonlat, ring, pin), 4)
    return row


def score_building(
    points: shell.ShellPoints,
    house: Mapping[str, Any],
    nodes: int,
    *,
    max_nodes: int = lc.MAX_NODES,
    reads: int = READS,
) -> dict[str, Any]:
    """One cached building under both areas. Past the tile limit the gather reads the area as
    it was (``area_note``), so ``footprint`` is then the ``fixed`` row."""
    ring = [(float(p[0]), float(p[1])) for p in house["ring"]]
    pin = (float(house["pin"][0]), float(house["pin"][1]))
    fixed_box, wide_box = areas(pin, ring)
    structure = {
        "source": structures.SOURCE,
        "name": structures.NAME,
        "area_m2": house["area_m2"],
        "outline": [list(p) for p in ring],
    }
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    span = (
        lc.ground_m((min(xs), pin[1]), (max(xs), pin[1])),
        lc.ground_m((pin[0], min(ys)), (pin[0], max(ys))),
    )
    fixed = score_read(crop(points, fixed_box), pin, fixed_box, structure, reads=reads)
    widened = wide_box != fixed_box
    over_limit = widened and nodes > max_nodes
    if not widened or over_limit:
        sized = fixed
    else:
        sized = score_read(crop(points, wide_box), pin, wide_box, structure, reads=reads)
    return {
        "class": house.get("class"),
        "occupancy": house.get("occupancy"),
        "area_m2": house["area_m2"],
        "span_m": [round(v, 1) for v in span],
        "widened": widened,
        "over_tile_limit": over_limit,
        "fixed": fixed,
        "footprint": sized,
    }


def _same(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return bool(a["labels"] == b["labels"] and a["roof_plan_m2"] == b["roof_plan_m2"])


def tally(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One area's rows: how many buildings get each row, the roof against the footprint, CPU."""
    with_roof = [r for r in rows if "roof" in r["labels"]]
    overlaps = [float(r["overlap"]) for r in with_roof if "overlap" in r]
    off = [abs(float(r["size_ratio"]) - 1) * 100 for r in with_roof if "size_ratio" in r]
    why: Counter[str] = Counter()
    for r in rows:
        if "roof" not in r["labels"]:
            why[str(r["shell_code"] or r["skipped"].get("roof", "not drafted"))[:80]] += 1
    cpu = [float(r["cpu_s"]) for r in rows]
    again = [float(r["cpu_rereads_s"]) for r in rows if r["cpu_rereads_s"] is not None]
    return {
        "buildings": len(rows),
        "all_three": sum(1 for r in rows if len(r["labels"]) == 3),
        "some": sum(1 for r in rows if 0 < len(r["labels"]) < 3),
        "none": sum(1 for r in rows if not r["labels"]),
        "roof": len(with_roof),
        "siding": sum(1 for r in rows if "siding" in r["labels"]),
        "gutter": sum(1 for r in rows if "gutter" in r["labels"]),
        "overlap_median": round(statistics.median(overlaps), 3) if overlaps else None,
        "overlap_under_half": sum(1 for o in overlaps if o < 0.5),
        "overlap_080_or_more": sum(1 for o in overlaps if o >= 0.8),
        "area_off_pct_median": round(statistics.median(off), 1) if off else None,
        "no_roof_because": dict(why.most_common()),
        "cpu_s_median": round(statistics.median(cpu), 2) if cpu else None,
        "cpu_s_max": max(cpu) if cpu else None,
        "cpu_rereads_s_median": round(statistics.median(again), 2) if again else None,
        "cpu_rereads_s_max": max(again) if again else None,
    }


def summarize(
    buildings: Mapping[str, Mapping[str, Any]], results: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    rows = list(buildings.values())
    wide = {h: b for h, b in buildings.items() if b["widened"]}
    inside = {h: b for h, b in buildings.items() if not b["widened"]}
    read = [results[h] for h in buildings if h in results]
    doc: dict[str, Any] = {
        "collected": dict(Counter(str(r.get("outcome")) for r in results.values())),
        "buildings": len(rows),
        "by_class": dict(Counter(str(b["class"]) for b in rows).most_common()),
        "area_m2_median": round(statistics.median(float(b["area_m2"]) for b in rows), 0),
        "area_m2_max": max(float(b["area_m2"]) for b in rows),
        "wider_than_80_m": sum(1 for b in rows if max(b["span_m"]) > 80),
        "past_the_fixed_area": len(wide),
        "over_tile_limit": sorted(h for h, b in buildings.items() if b["over_tile_limit"]),
        "nodes_median": statistics.median(int(r["nodes"]) for r in read),
        "nodes_max": max(int(r["nodes"]) for r in read),
        "read_seconds_median": statistics.median(float(r["lidar_seconds"]) for r in read),
        "read_seconds_max": max(float(r["lidar_seconds"]) for r in read),
        "bytes_max": max(int(r["bytes"]) for r in read),
        "fixed": tally([b["fixed"] for b in rows]),
        "footprint": tally([b["footprint"] for b in rows]),
        "roof_gained": sorted(
            h
            for h, b in buildings.items()
            if "roof" in b["footprint"]["labels"] and "roof" not in b["fixed"]["labels"]
        ),
        "roof_lost": sorted(
            h
            for h, b in buildings.items()
            if "roof" in b["fixed"]["labels"] and "roof" not in b["footprint"]["labels"]
        ),
        "inside_unchanged": sum(1 for b in inside.values() if _same(b["fixed"], b["footprint"])),
        "inside": len(inside),
    }
    if wide:
        doc["past_fixed"] = tally([b["fixed"] for b in wide.values()])
        doc["past_footprint"] = tally([b["footprint"] for b in wide.values()])
    return doc


def markdown(doc: Mapping[str, Any]) -> str:
    def cell(value: Any) -> str:
        return "none" if value is None else str(value)

    names = (
        ("Buildings with a roof row", "roof"),
        ("with a siding row", "siding"),
        ("with a gutter row", "gutter"),
        ("with all three rows", "all_three"),
        ("with no row", "none"),
        ("Of roof rows: overlap with the footprint on record, median", "overlap_median"),
        ("Of roof rows: overlap under 0.5", "overlap_under_half"),
        ("Of roof rows: overlap 0.8 or more", "overlap_080_or_more"),
        ("Of roof rows: plan area off the footprint's, median %", "area_off_pct_median"),
        ("Shell CPU seconds, median", "cpu_s_median"),
        ("Shell CPU seconds, most", "cpu_s_max"),
        ("Nine re-reads CPU seconds, median", "cpu_rereads_s_median"),
        ("Nine re-reads CPU seconds, most", "cpu_rereads_s_max"),
    )
    lines = [
        "# Buildings that are not houses, under the two areas of lidar",
        "",
        f"{doc['buildings']} buildings with points ({doc['by_class']}); footprint median "
        f"{doc['area_m2_median']:.0f} m2, largest {doc['area_m2_max']:.0f}; "
        f"{doc['wider_than_80_m']} wider than 80 m; {doc['past_the_fixed_area']} whose footprint "
        "plus 10 m passes the 80 m square; over the tile limit: "
        f"{doc['over_tile_limit'] or 'none'}.",
        f"The larger read: tiles median {doc['nodes_median']}, most {doc['nodes_max']}; seconds "
        f"median {doc['read_seconds_median']:.0f}, most {doc['read_seconds_max']:.0f}; largest "
        f"download {doc['bytes_max'] / 1e6:.0f} MB. Collected: {doc['collected']}.",
        "",
        "| | 80 m square (`fixed`) | Grown to the footprint (`footprint`) |",
        "|---|---|---|",
    ]
    lines += [
        f"| {title} | {cell(doc['fixed'][key])} | {cell(doc['footprint'][key])} |"
        for title, key in names
    ]
    if "past_fixed" in doc:
        lines += [
            "",
            f"The {doc['past_the_fixed_area']} buildings past the 80 m square alone:",
            "",
            "| | `fixed` | `footprint` |",
            "|---|---|---|",
        ]
        lines += [
            f"| {title} | {cell(doc['past_fixed'][key])} | {cell(doc['past_footprint'][key])} |"
            for title, key in names[:9]
        ]
    lines += [
        "",
        f"Inside the square: {doc['inside_unchanged']} of {doc['inside']} are the same rows and "
        f"the same roof under both. Roof row gained: {len(doc['roof_gained'])} "
        f"({', '.join(doc['roof_gained']) or 'none'}); lost: "
        f"{', '.join(doc['roof_lost']) or 'none'}.",
        "",
        "No roof row because:",
        "",
        "| Reason | `fixed` | `footprint` |",
        "|---|---|---|",
    ]
    reasons = list(
        dict.fromkeys([*doc["fixed"]["no_roof_because"], *doc["footprint"]["no_roof_because"]])
    )
    lines += [
        f"| {reason} | {doc['fixed']['no_roof_because'].get(reason, 0)} | "
        f"{doc['footprint']['no_roof_because'].get(reason, 0)} |"
        for reason in reasons
    ]
    return "\n".join(lines) + "\n"


def run_score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    results = {p.parent.name: lc._read(p) for p in sorted((out / "houses").glob("b*/result.json"))}
    buildings: dict[str, dict[str, Any]] = {}
    for name, res in results.items():
        sub = out / "houses" / name
        if not (sub / "points.npz").is_file():
            continue
        house = lc._read(sub / "house.json")
        buildings[name] = score_building(
            measure_points.load_points(sub), house, int(res["nodes"]), max_nodes=args.max_nodes
        )
        row = buildings[name]["footprint"]
        rec.case(
            name,
            "passed" if row["labels"] else "failed",
            detail={"fixed": buildings[name]["fixed"]["labels"], "footprint": row["labels"]},
        )
        print(name, buildings[name]["fixed"]["labels"], row["labels"], flush=True)
    doc = summarize(buildings, results)
    lc._write(out / "buildings.json", {"summary": doc, "buildings": buildings})
    text = markdown(doc)
    (out / "buildings.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"buildings": len(buildings)})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evals.lidar_buildings", description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    collect = sub.add_parser("collect")
    collect.add_argument("--out", type=Path, required=True)
    collect.add_argument("--n", type=int, default=60)
    collect.add_argument("--min-m2", type=float, default=300.0, dest="min_m2")
    collect.add_argument("--seed", type=int, default=136)
    collect.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    collect.add_argument("--block-groups", type=Path, required=True, dest="block_groups")
    score = sub.add_parser("score")
    score.add_argument("--out", type=Path, required=True)
    score.add_argument("--max-nodes", type=int, default=lc.MAX_NODES, dest="max_nodes")
    args = parser.parse_args(argv)
    if args.stage == "collect" and (args.n < 1 or args.min_m2 <= 0):
        parser.error("--n and --min-m2 must be positive")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "collect":
        return asyncio.run(run_collect(args))
    return run_score(args)


if __name__ == "__main__":
    sys.exit(main())
