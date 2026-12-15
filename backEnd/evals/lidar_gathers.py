"""The product's own gather at the pins of a coverage run, under the product's settings, beside
what an earlier run drafted at the same pins (EVAL_REPORT 138).

The earlier harnesses score a house's stored points under one setting at a time
(:mod:`evals.lidar_setups`). This one runs :meth:`basis.geo.gather.Gatherer.run` itself at each
pin, live, with the settings as ``basis.config.Settings`` has them and the two feature switches
on (``GEO_SHELL``, ``GEO_STRUCTURE``), and drafts the exterior rows from the record it stores,
through the same function the activity uses. So it measures every setting at once, in the order
the product applies them: the area read, the federal lidar, the second source where there is
none, the shell, the re-read wall height, the footprint on record, the drafts and their checks.

The gather is given no parcel layer and no photograph source: the area read starts from the
80 m square, as the coverage run read it, so a house's outcome here is comparable with its
outcome there. What a parcel and a typed address change is another section's question.

Stages (free: public sources, no key, no model call):

``run``    one gather a house, kept in ``houses/<h>/gather.json``; a house already kept is not
           asked again. ``--part 2/4`` takes every fourth house, so four runs share the work.
``score``  the outcomes, rows, sources, areas and seconds; each house against ``--before`` (a
           setups run and a setup's name); one reader's readings of the roofs (``--readings``),
           carried to a draft only while its roof and gutter are the ones read (``--read``: the
           rows the readings were made on, ``<file>::<setup>`` for a setups run).

Run from ``backEnd/``::

    uv run python -m evals.lidar_gathers run --from <coverage run> --out <folder>
    uv run python -m evals.lidar_gathers score --from <coverage run> --out <folder> \
        --before <setups.json> --before-setup "as read" \
        --read "<setups.json>::old classes" --readings <readings.json> ...
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Final

from basis.activities.draft_inputs import shell_source
from basis.config import Settings
from basis.domain import measure_drafts as md
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.http import PoliteClient
from basis.geo.store import GatherRow, MemoryGeoStore
from basis.storage import LocalStorage
from evals import lidar_coverage as lc
from evals import record

COMPONENT: Final = "lidar_gathers"
VERSION: Final = "v1"
#: A roof is the one a reader read while its roof and gutter rows are within this of the
#: quantities read: a translation (the datum) or a wall height moves neither.
SAME_ROOF: Final = 0.005
OUTCOMES: Final = ("drafted", "partial", "refused", "no_lidar", "failed")
#: A drafted roof, by what one reader made of it. ``not opened``: the roof an earlier run
#: drafted and nobody opened, because it agreed with the footprint on record (section 130.3
#: counts those with the roofs that follow). ``new``: a roof no reading was made of.
READINGS: Final = ("fits", "unclear", "wrong", "not opened", "new")


def product_config(settings: Settings) -> GatherConfig:
    """The gather as the product's settings make it, with the shell and the footprint on
    record on (their switches are off by default) and the yearly photographs off (no
    photograph source is given)."""
    return replace(GatherConfig.of(settings), history=False, lidar=True, shell=True, structure=True)


def draft_settings(settings: Settings) -> dict[str, Any]:
    return {
        "cut_roof": settings.measure_drafts_cut_roof,
        "size_check": settings.measure_drafts_size_check,
        "wall_height": settings.measure_drafts_wall_height,
    }


# ------------------------------------------------------------------ one house


async def gather_one(client: PoliteClient, pin: lc.LonLat, config: GatherConfig) -> dict[str, Any]:
    """One gather at the pin through the product's gatherer, with no parcel layer and no
    photograph source: what it stored (the lidar record, the sources' outcomes), the
    incidents, the heartbeats and what it cost."""
    store = MemoryGeoStore()
    gather_id = uuid.uuid4()
    store.gathers[gather_id] = GatherRow(gather_id, uuid.uuid4(), "queued", 1, pin[1], pin[0])
    beats: list[tuple[float, str]] = []
    started, before = time.monotonic(), client.requests
    with tempfile.TemporaryDirectory() as folder:
        gatherer = Gatherer(
            store,
            LocalStorage(Path(folder)),
            "bucket",
            client,
            config=config,
            sources=(),
            heartbeat=lambda step: beats.append((round(time.monotonic() - started, 1), str(step))),
        )
        status = await gatherer.run(gather_id)
    done = store.finished.get(gather_id) or {}
    return {
        "status": status,
        "seconds": round(time.monotonic() - started, 2),
        "requests": client.requests - before,
        "sources": [o for o in done.get("sources", []) if o.get("kind") in ("lidar", "structure")],
        "lidar": done.get("lidar"),
        "incidents": [
            {"source": i.source_id, "code": i.code, "detail": i.detail} for i in store.incidents
        ],
        "beats": [list(b) for b in beats],
    }


def score_house(
    kept: Mapping[str, Any], pin: lc.LonLat, drafting: Mapping[str, Any]
) -> dict[str, Any]:
    """What the product drafts from one kept gather: the rows, their quantities, why a row was
    not drafted, the source the points came from and the roof against the footprint on
    record. Pure."""
    lidar = kept.get("lidar")
    row: dict[str, Any] = {
        "seconds": kept.get("seconds"),
        "requests": kept.get("requests"),
        "incidents": [i["code"] for i in kept.get("incidents", [])],
        "labels": [],
        "quantities": {},
    }
    if kept.get("status") != "succeeded":
        return {**row, "outcome": "failed"}
    if not isinstance(lidar, Mapping):
        failed = [o for o in kept.get("sources", []) if o.get("status") == "failed"]
        return {**row, "outcome": "failed" if failed else "no_lidar"}
    stored = lidar.get("shell")
    structure = lidar.get("structure")
    row.update(
        source=lidar.get("source") or "us-3dep-lidar",
        project=lidar.get("project"),
        year=lidar.get("year"),
        area=lidar.get("area", "fixed"),
        density_per_m2=lidar.get("density_per_m2"),
        summary_building=lidar.get("building") is not None,
    )
    if lidar.get("area_note"):
        row["area_note"] = lidar["area_note"]
    if not isinstance(stored, Mapping) or stored.get("method") is None:
        code = stored.get("code") if isinstance(stored, Mapping) else None
        return {**row, "outcome": "refused", "shell_code": code}
    source = shell_source("gathers", lidar, stored)
    drafts, skipped = md.exterior_drafts(source, {}, {}, **drafting)
    labels = [label for label in lc.LABELS if label in drafts]
    row.update(
        outcome=lc.outcome_of(labels),
        labels=labels,
        skipped={label: skipped[label] for label in lc.LABELS if label in skipped},
        shell_code=stored.get("code"),
        roof_plan_m2=stored.get("roof_plan_m2"),
        eave_main_m=stored.get("eave_main_m"),
        quantities={
            label: f"{drafts[label].record['quantity']} {drafts[label].record['unit']}"
            for label in labels
        },
        source_text=source.text,
    )
    height = stored.get("wall_height")
    if isinstance(height, Mapping):
        row["wall_height_steady"] = bool(height.get("steady"))
    verdict = md.size_verdict(stored, structure if isinstance(structure, Mapping) else None)
    if verdict is not None:
        row["size_ratio"] = float(verdict.ratio)
    roof = stored.get("roof_outline")
    ring = structure.get("outline") if isinstance(structure, Mapping) else None
    if isinstance(roof, list) and len(roof) >= 3 and isinstance(ring, list) and len(ring) >= 3:
        row["overlap"] = round(lc._overlap(roof, ring, pin), 4)
    return row


# ------------------------------------------------------------------ the summary


def _number(quantity: str) -> float:
    return float(quantity.split()[0])


def same_roof(now: Mapping[str, str], read: Mapping[str, str]) -> bool:
    """Whether the drafted roof is the one a reader read: the roof row there in both and within
    :data:`SAME_ROOF` of the quantity read, and the gutter row the same way or in neither."""
    if "roof" not in now or "roof" not in read or ("gutter" in now) != ("gutter" in read):
        return False
    for label in ("roof", "gutter"):
        if label not in now:
            continue
        a, b = _number(now[label]), _number(read[label])
        if abs(a - b) > SAME_ROOF * max(abs(b), 1e-9):
            return False
    return True


def why_short(why: str) -> str:
    """A reason a row was not drafted, without its house's own figures, so houses refused for
    the same reason count together."""
    head = why.split(":")[0].split(" (")[0]
    words = [w for w in head.split() if not any(c in "0123456789" for c in w)]
    return " ".join(words)[:70]


def before_outcome(row: Mapping[str, Any] | None, stored: Mapping[str, Any]) -> str:
    """A house's outcome in the earlier run, in this harness's words. A house the earlier run
    had no points for was not scored there: it had no lidar."""
    if row is None:
        return "no_lidar" if stored.get("outcome") in ("no_points", "no_project") else "failed"
    return str(row["outcome"])


def summarize(
    rows: Mapping[str, Mapping[str, Any]],
    stored: Mapping[str, Mapping[str, Any]],
    before: Mapping[str, Mapping[str, Any]],
    *,
    readings: Mapping[str, str] | None = None,
    read: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """``rows``: every gathered house's scored row; ``stored``: the coverage run's result for
    every house asked; ``before``: the earlier run's row for each house it scored; ``readings``
    were made on the drafts in ``read`` (a house's row there). A roof that is the one in
    ``read`` keeps its reading, or is ``not opened`` when nobody read it; any other is ``new``."""
    then = {h: before_outcome(before.get(h), stored[h]) for h in rows}
    moved = Counter((then[h], str(r["outcome"])) for h, r in rows.items())
    drafted = [h for h, r in rows.items() if "roof" in r["labels"]]
    seconds = [float(r["seconds"]) for r in rows.values() if r.get("seconds") is not None]
    requests = [int(r["requests"]) for r in rows.values() if r.get("requests") is not None]
    overlaps = [float(rows[h]["overlap"]) for h in drafted if "overlap" in rows[h]]
    doc: dict[str, Any] = {
        "asked": len(stored),
        "gathered": len(rows),
        "outcomes": {k: sum(r["outcome"] == k for r in rows.values()) for k in OUTCOMES},
        "outcomes_before": {k: sum(v == k for v in then.values()) for k in OUTCOMES},
        "moved": [
            {"before": a, "now": b, "houses": n}
            for (a, b), n in sorted(moved.items(), key=lambda item: (-item[1], item[0]))
        ],
        "moved_houses": {
            f"{a} -> {b}": sorted(h for h in rows if (then[h], rows[h]["outcome"]) == (a, b))
            for (a, b) in moved
            if a != b
        },
        "rows": {k: sum(k in r["labels"] for r in rows.values()) for k in lc.LABELS},
        "rows_before": {k: sum(k in r["labels"] for r in before.values()) for k in lc.LABELS},
        "sources": dict(Counter(str(r["source"]) for r in rows.values() if "source" in r)),
        "areas": dict(Counter(str(r["area"]) for r in rows.values() if "area" in r)),
        "area_notes": sorted(h for h, r in rows.items() if "area_note" in r),
        "refusals": dict(
            Counter(str(r.get("shell_code")) for r in rows.values() if r["outcome"] == "refused")
        ),
        "rows_not_drafted": dict(
            Counter(
                f"{label}: {why_short(why)}"
                for r in rows.values()
                for label, why in r.get("skipped", {}).items()
            )
        ),
        "wall_height_not_steady": sorted(
            h for h, r in rows.items() if r.get("wall_height_steady") is False
        ),
        "incidents": {h: r["incidents"] for h, r in rows.items() if r["incidents"]},
        "seconds": _spread(seconds),
        "requests": _spread(requests),
        "overlap": {
            "houses": len(overlaps),
            "median": round(statistics.median(overlaps), 3) if overlaps else None,
            "under_half": sum(v < 0.5 for v in overlaps),
        },
    }
    if readings is not None:
        by: dict[str, list[str]] = {k: [] for k in READINGS}
        for h in drafted:
            was = None if read is None else read.get(h)
            if was is None or not same_roof(rows[h]["quantities"], was["quantities"]):
                by["new"].append(h)
            else:
                reading = readings.get(h)
                by[reading if reading in ("fits", "unclear", "wrong") else "not opened"].append(h)
        doc["roofs"] = len(drafted)
        doc["roofs_by_reading"] = by
        doc["read_wrong_and_gone"] = sorted(
            h for h, v in readings.items() if v == "wrong" and h in rows and h not in drafted
        )
        doc["read_fits_and_gone"] = sorted(
            h for h, v in readings.items() if v == "fits" and h in rows and h not in drafted
        )
    return doc


def _spread(values: Sequence[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": round(statistics.median(ordered), 1),
        "p90": round(ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))], 1),
        "max": round(ordered[-1], 1),
        "total": round(sum(ordered), 1),
    }


def markdown(doc: Mapping[str, Any], before_name: str) -> str:
    lines = [
        "# The product's gather at a coverage run's pins",
        "",
        f"{doc['gathered']} houses gathered of {doc['asked']} asked. Before: {before_name}.",
        "",
        "| Outcome | Before | Now |",
        "|---|---|---|",
    ]
    names = {
        "drafted": "Siding, roof and gutter drafted",
        "partial": "Some rows drafted",
        "refused": "Lidar read, nothing drafted",
        "no_lidar": "No lidar",
        "failed": "A source failed",
    }
    for key in OUTCOMES:
        lines.append(f"| {names[key]} | {doc['outcomes_before'][key]} | {doc['outcomes'][key]} |")
    for label in lc.LABELS:
        lines.append(f"| ... {label} rows | {doc['rows_before'][label]} | {doc['rows'][label]} |")
    lines += ["", "| From | To | Houses |", "|---|---|---|"]
    lines += [f"| {m['before']} | {m['now']} | {m['houses']} |" for m in doc["moved"]]
    for key, houses in sorted(doc["moved_houses"].items()):
        lines.append(f"\n{key}: {', '.join(houses)}")
    lines += [
        "",
        f"Sources: {doc['sources']}. Areas: {doc['areas']} (not grown: {doc['area_notes']}).",
        f"Refused shells: {doc['refusals']}. Rows not drafted: {doc['rows_not_drafted']}.",
        f"Wall height not steady: {', '.join(doc['wall_height_not_steady']) or 'none'}.",
        f"Seconds a gather: {doc['seconds']}. Requests: {doc['requests']}.",
        f"Overlap with the footprint on record: {doc['overlap']}.",
        f"Incidents: {doc['incidents'] or 'none'}.",
    ]
    if "roofs_by_reading" in doc:
        lines += ["", f"| Of {doc['roofs']} roofs drafted | Houses |", "|---|---|"]
        lines += [f"| {k} | {len(v)} |" for k, v in doc["roofs_by_reading"].items()]
        lines.append(f"\nNew: {', '.join(doc['roofs_by_reading']['new']) or 'none'}")
        lines.append(f"Read wrong, no longer drafted: {', '.join(doc['read_wrong_and_gone'])}")
        lines.append(f"Read as fitting, no longer drafted: {', '.join(doc['read_fits_and_gone'])}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the stages


def houses_of(source: Path, only: Sequence[str] | None, part: tuple[int, int]) -> list[str]:
    names = sorted(p.parent.name for p in (source / "houses").glob("*/house.json"))
    if only:
        names = [n for n in names if n in set(only)]
    return [n for i, n in enumerate(names) if i % part[1] == part[0] - 1]


async def run_run(args: argparse.Namespace) -> int:
    out: Path = args.out
    config = product_config(Settings(_env_file=None))
    client = PoliteClient(host_interval_s=args.interval_s)
    try:
        for name in houses_of(args.source, args.houses, args.part):
            sub = out / "houses" / name
            if (sub / "gather.json").is_file():
                continue
            house = lc._read(args.source / "houses" / name / "house.json")
            pin = (float(house["pin"][0]), float(house["pin"][1]))
            kept = await gather_one(client, pin, config)
            sub.mkdir(parents=True, exist_ok=True)
            lc._write(sub / "gather.json", {"pin": list(pin), **kept})
            lidar = kept["lidar"] or {}
            shell = lidar.get("shell") or {}
            print(
                name,
                kept["status"],
                kept["seconds"],
                lidar.get("source") or ("us-3dep-lidar" if lidar else None),
                lidar.get("area"),
                shell.get("code") or ("shell" if shell else None),
                flush=True,
            )
    finally:
        await client.aclose()
    return 0


def load_readings(paths: Sequence[Path]) -> dict[str, str] | None:
    """Later files replace earlier ones house by house (a draft read again)."""
    if not paths:
        return None
    out: dict[str, str] = {}
    for path in paths:
        doc = lc._read(path)
        houses = doc.get("houses", doc)
        out.update(
            {h: str(v["reading"] if isinstance(v, Mapping) else v) for h, v in houses.items()}
        )
    return out


def load_rows(specs: Sequence[str]) -> dict[str, dict[str, Any]] | None:
    """The rows readings were made on, house by house; later files replace earlier ones.
    ``<file>::<setup>`` takes one setup's rows from a setups run; ``<file>`` a run's rows."""
    if not specs:
        return None
    out: dict[str, dict[str, Any]] = {}
    for spec in specs:
        path, _, setup = spec.partition("::")
        houses = lc._read(Path(path))["houses"]
        if setup:
            houses = {h: by[setup] for h, by in houses.items() if setup in by}
        out.update({h: r for h, r in houses.items() if "quantities" in r})
    return out


def run_score(args: argparse.Namespace) -> int:
    out: Path = args.out
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    settings = Settings(_env_file=None)
    drafting = draft_settings(settings)
    stored = {
        p.parent.name: lc._read(p) for p in sorted((args.source / "houses").glob("*/result.json"))
    }
    rows: dict[str, dict[str, Any]] = {}
    for path in sorted((out / "houses").glob("*/gather.json")):
        kept = lc._read(path)
        name = path.parent.name
        rows[name] = score_house(kept, (kept["pin"][0], kept["pin"][1]), drafting)
        rec.case(
            name,
            "passed" if "roof" in rows[name]["labels"] else "failed",
            detail={"outcome": rows[name]["outcome"], "rows": rows[name]["labels"]},
        )
    earlier = lc._read(args.before)["houses"]
    before = {h: by[args.before_setup] for h, by in earlier.items() if args.before_setup in by}
    doc = summarize(
        rows,
        {h: stored[h] for h in stored},
        before,
        readings=load_readings(args.readings),
        read=load_rows(args.read),
    )
    doc["settings"] = {
        **drafting,
        **{k: str(v) for k, v in asdict(product_config(settings)).items()},
    }
    lc._write(out / "gathers.json", {"summary": doc, "houses": rows})
    text = markdown(doc, f"{args.before_setup} ({args.before.parent.name})")
    (out / "gathers.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"gathered": doc["gathered"], "outcomes": doc["outcomes"]})
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.lidar_gathers")
    sub = parser.add_subparsers(dest="stage", required=True)
    run = sub.add_parser("run")
    score = sub.add_parser("score")
    for stage in (run, score):
        stage.add_argument("--from", dest="source", type=Path, required=True, help="a coverage run")
        stage.add_argument("--out", type=Path, required=True)
    run.add_argument("--houses", help="names, comma-separated; every house when left out")
    run.add_argument("--part", default="1/1", help="i/n: every n-th house, starting at the i-th")
    run.add_argument("--interval-s", type=float, default=1.0, dest="interval_s")
    score.add_argument("--before", type=Path, required=True, help="a setups run's setups.json")
    score.add_argument("--before-setup", required=True, dest="before_setup")
    score.add_argument("--readings", type=Path, action="append", default=[])
    score.add_argument("--read", action="append", default=[], help="<rows file>[::<setup>]")
    args = parser.parse_args(argv)
    if args.out.resolve() == args.source.resolve():
        parser.error("--out must be a new folder: a run's record replaces the one there")
    if args.stage == "run":
        args.houses = [n.strip() for n in (args.houses or "").split(",") if n.strip()] or None
        try:
            i, n = (int(v) for v in args.part.split("/"))
        except ValueError:
            parser.error("--part is i/n, as in 2/4")
        if not 1 <= i <= n:
            parser.error("--part is i/n with i from 1 to n")
        args.part = (i, n)
    elif args.readings and not args.read:
        parser.error("--readings needs --read: the rows the readings were made on")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    if args.stage == "run":
        return asyncio.run(run_run(args))
    return run_score(args)


if __name__ == "__main__":
    sys.exit(main())
