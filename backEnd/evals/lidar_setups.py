"""``python -m evals.lidar_setups``: the coverage houses of :mod:`evals.lidar_coverage` scored
again under named product setups, side by side (EVAL_REPORT 133 onwards).

Section 130 read 199 houses once and kept every house's points. Each change to the shell or to
the drafting that follows is a question about those same houses: how many drafts does it add
or take away, and which. This harness answers it without the network: a house's cached points
go through :func:`basis.geo.shell.derive` with a setup's arguments and the result through
:func:`basis.domain.measure_drafts.exterior_drafts` with a setup's settings, exactly as the
gather and ``process_assets`` call them.

**Setups** (:data:`SETUPS`) are named in the product's own settings. The first one given is the
baseline the others are compared with.

**The second source.** ``MEASURE_DRAFTS_SIZE_CHECK`` needs the building footprint on record at
each pin. ``--structures fetch`` asks the product's own reader for it
(:func:`basis.geo.structures.structure_at`, one request a house) and keeps the answers in the
run's folder; ``--structures PATH`` reads a kept file. Without either, a setup with the check
on has nothing to compare with and says so.

**Readings.** One reader's ``fits`` / ``wrong`` / ``unclear`` of a house's drafted roof on a
picture (section 130.3) belongs to the draft that was read. ``--read-on`` names the setup the
readings were made on: under another setup a reading is carried only while the house's
drafted quantities are the ones read, and a draft that changed is counted as changed and not
read, never as right or wrong.

**Rules.** :func:`rule_table` scores candidate size rules (a range for the drafted roof over
the footprint on record; a floor on their overlap) on the baseline's drafts: how many of the
drafts read wrong, read as fitting, not settled and not read each rule would refuse.

Public data only, nothing paid. The houses are private homes: every file this writes goes
under the private data directory.

Usage (from ``backEnd/``)::

    uv run python -m evals.lidar_setups --from RUN --out NEW --setups "131 on,size check" \\
        --structures fetch --readings RUN/picture_readings.json --read-on "131 on"
"""

from __future__ import annotations

import argparse
import asyncio
import math
import statistics
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal

from basis.domain import measure_drafts as md
from basis.geo import lidar, shell, structures
from basis.geo.http import PoliteClient, SourceError
from evals import lidar_coverage as lc
from evals import measure_points, record

COMPONENT: Final = "lidar_setups"
VERSION: Final = "v1"
LonLat = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Setup:
    name: str
    what: str  # the product settings, in their own names
    derive: Mapping[str, Any] = field(default_factory=dict)  # beyond shell.derive's defaults
    cut_roof: md.CutRoof = "draft"
    size_check: md.SizeCheck = "off"
    #: Which stored read of the house: the product's first project, or the one a coverage
    #: run's ``newer`` stage kept (``houses/<h>/newer``) where it has one.
    read: Literal["first", "newer"] = "first"
    #: ``GEO_SHELL_HEIGHT_READS`` and ``MEASURE_DRAFTS_WALL_HEIGHT`` (section 135).
    height_reads: int = 1
    wall_height: md.WallHeightUse = "eave"
    #: ``GEO_SHELL_KEEP`` (section 154): the roof read again kept to the footprint on record.
    keep: shell.KeepWhen = "off"


SETUPS: Final[dict[str, Setup]] = {
    s.name: s
    for s in (
        Setup(
            "as read",
            "GEO_SHELL_PIECES all, MEASURE_DRAFTS_CUT_ROOF draft: the product as section 130 "
            "read it",
        ),
        Setup(
            "131 on",
            "GEO_SHELL_PIECES one, MEASURE_DRAFTS_CUT_ROOF refuse (section 131, on by default "
            "since section 132)",
            {"pieces": "one"},
            "refuse",
        ),
        Setup(
            "size check",
            "as 131 on, and MEASURE_DRAFTS_SIZE_CHECK refuse against the footprint on record "
            "(GEO_STRUCTURE)",
            {"pieces": "one"},
            "refuse",
            "refuse",
        ),
        Setup(
            "old classes",
            "as size check, and GEO_SHELL_OLD_CLASSES read (section 134)",
            {"pieces": "one", "old_classes": "read"},
            "refuse",
            "refuse",
        ),
        Setup(
            "newer project",
            "as old classes, and the project ranked by the two-digit year at the end of its "
            "name (GEO_LIDAR_SUFFIX_YEAR): the house's stored read of that project where the "
            "ranking changes it",
            {"pieces": "one", "old_classes": "read"},
            "refuse",
            "refuse",
            "newer",
        ),
        Setup(
            "wall height",
            "as old classes, and GEO_SHELL_HEIGHT_READS 9 with MEASURE_DRAFTS_WALL_HEIGHT "
            "reread (section 135)",
            {"pieces": "one", "old_classes": "read"},
            "refuse",
            "refuse",
            height_reads=9,
            wall_height="reread",
        ),
        *(
            Setup(
                name,
                f"as wall height, and GEO_SHELL_WALL_PLANES drop: a fitted plane steeper than "
                f"{angle:g} degrees is a wall, not roof (section 150{note})",
                {
                    "pieces": "one",
                    "old_classes": "read",
                    "wall_planes": "drop",
                    **({} if angle == shell.WALL_ANGLE_DEG else {"wall_angle_deg": angle}),
                },
                "refuse",
                "refuse",
                height_reads=9,
                wall_height="reread",
            )
            for name, angle, note in (
                ("wall planes", shell.WALL_ANGLE_DEG, ""),
                ("wall planes at 60", 60.0, "; the angle is not a product setting"),
                ("wall planes at 80", 80.0, "; the angle is not a product setting"),
            )
        ),
    )
}

#: Candidate size rules: the range the drafted roof's plan area may be of the footprint's.
RANGES: Final = ((0.5, 2.0), (0.4, 2.5), (0.6, 1.67), (0.67, 1.5), (0.5, 1.5), (0.75, 1.33))
#: Candidate overlap rules: the least overlap (intersection over union) with the footprint.
OVERLAPS: Final = (0.1, 0.2, 0.3, 0.5)
READINGS: Final = ("wrong", "fits", "unclear", "unread")


# ------------------------------------------------------------------ one house


def score(
    points: shell.ShellPoints,
    pin: LonLat,
    box_lonlat: Sequence[float],
    setups: Sequence[Setup],
    *,
    project: str | None = None,
    structure: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """One house under every setup: the rows drafted, their quantities, why a row was not,
    and the drafted roof against the footprint on record (the product's own verdict, and the
    outlines' overlap). The shell is derived once per distinct set of arguments. Pure."""
    box = lc.mercator_box(box_lonlat)
    year = None if project is None else lidar.project_year(project)
    derived: dict[tuple[Any, ...], shell.Kept] = {}
    reread: dict[tuple[Any, ...], shell.WallHeight] = {}
    out: dict[str, dict[str, Any]] = {}
    for setup in setups:
        key = (*sorted(setup.derive.items()), setup.keep)
        if key not in derived:
            derived[key] = shell.derive_kept(
                points, pin[0], pin[1], box, structure, when=setup.keep, **setup.derive
            )
        drafted, how = derived[key].shell, derived[key].how
        stored = shell.as_record(drafted)
        if derived[key].note is not None:
            stored["kept_to_footprint"] = derived[key].note
        if setup.height_reads > 1 and drafted.eave_main_m is not None:  # as the gather does
            again = (*key, setup.height_reads)
            if again not in reread:
                reread[again] = shell.reread_wall_height(
                    points, pin[0], pin[1], box, reads=setup.height_reads, **how
                )
            stored["wall_height"] = shell.wall_height_record(reread[again])
        source = md.ShellSource("coverage", project, year, stored, structure)
        drafts, skipped = md.exterior_drafts(
            source,
            {},
            {},
            cut_roof=setup.cut_roof,
            size_check=setup.size_check,
            wall_height=setup.wall_height,
        )
        labels = [label for label in lc.LABELS if label in drafts]
        row: dict[str, Any] = {
            "outcome": lc.outcome_of(labels),
            "project": project,
            "labels": labels,
            "skipped": {label: skipped[label] for label in lc.LABELS if label in skipped},
            "shell_code": drafted.code,
            "reaches_box_edge": drafted.reaches_box_edge,
            "roof_plan_m2": drafted.roof_plan_m2,
            "roof_area_m2": drafted.roof_area_m2,
            "steepest_plane_deg": max((p.slope_deg for p in drafted.planes), default=None),
            "eave_main_m": drafted.eave_main_m,
            **({"wall_height": stored["wall_height"]} if "wall_height" in stored else {}),
            **(
                {"kept_to_footprint": stored["kept_to_footprint"]}
                if "kept_to_footprint" in stored
                else {}
            ),
            "quantities": {
                label: f"{drafts[label].record['quantity']} {drafts[label].record['unit']}"
                for label in labels
            },
        }
        verdict = md.size_verdict(stored, structure)
        if verdict is not None:
            row["size_ratio"] = float(verdict.ratio)
        ring = None if structure is None else structure.get("outline")
        if len(drafted.roof_outline_lonlat) >= 3 and isinstance(ring, list) and len(ring) >= 3:
            row["overlap"] = round(lc._overlap(drafted.roof_outline_lonlat, ring, pin), 4)
        out[setup.name] = row
    return out


# ------------------------------------------------------------------ the second source


async def fetch_structures(
    client: PoliteClient, pins: Mapping[str, LonLat]
) -> dict[str, dict[str, Any] | None]:
    """The footprint on record at every pin, through the product's reader. ``None``: the
    layer has none there. A house the source failed for is left out (asked again next run)."""
    out: dict[str, dict[str, Any] | None] = {}
    for name, (lon, lat) in pins.items():
        try:
            found = await structures.structure_at(client, lon, lat)
        except SourceError as exc:
            print(f"{name}: the structures source failed ({exc.code})", file=sys.stderr)
            continue
        out[name] = None if found is None else structures.as_record(found)
    return out


# ------------------------------------------------------------------ the summary


def roof_surface(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The drafted roofs' sloped area against their plan area (section 150): a roof's surface
    is its plan over the cosine of its pitch, 1.41 times at 45 degrees and 2 times at 60, so a
    ratio far over that is not a roof's. ``steep`` are the roofs that hold a fitted plane
    steeper than the code's line between a roof and a wall (60 degrees)."""
    roofs = {
        h: r
        for h, r in rows.items()
        if "roof" in r["labels"] and r.get("roof_area_m2") and r.get("roof_plan_m2")
    }
    ratio = {h: r["roof_area_m2"] / r["roof_plan_m2"] for h, r in roofs.items()}
    values = sorted(ratio.values())
    return {
        "roofs": len(roofs),
        "median": round(statistics.median(values), 3) if values else None,
        "p90": round(values[min(len(values) - 1, int(0.9 * len(values)))], 3) if values else None,
        "max": round(values[-1], 2) if values else None,
        "over_1_41": sorted(h for h, v in ratio.items() if v > math.sqrt(2)),
        "over_2": sorted(h for h, v in ratio.items() if v > 2),
        "steep": sorted(h for h, r in roofs.items() if (r.get("steepest_plane_deg") or 0) > 60),
        "area_m2": round(sum(r["roof_area_m2"] for r in roofs.values()), 1),
        "plan_m2": round(sum(r["roof_plan_m2"] for r in roofs.values()), 1),
    }


def reading_of(
    name: str,
    row: Mapping[str, Any],
    read: Mapping[str, Any] | None,
    readings: Mapping[str, str],
) -> str:
    """The reading that holds for this house's draft under this setup: the reader's, while
    the drafted quantities are the ones read; ``changed`` when they are not; ``unread``."""
    if not row["labels"]:
        return "none"
    if read is not None and row["quantities"] != {
        k: v for k, v in read["quantities"].items() if k in row["quantities"]
    }:
        return "changed"
    return readings.get(name, "unread")


def summarize(
    houses: Mapping[str, Mapping[str, Mapping[str, Any]]],
    stored: Mapping[str, Mapping[str, Any]],
    names: Sequence[str],
    *,
    readings: Mapping[str, str] | None = None,
    read_on: str | None = None,
) -> dict[str, Any]:
    """``houses``: every scored house's rows by setup; ``stored``: every asked house's stored
    result (a house with no points is the same under every setup); ``names``: the setups, the
    baseline first; ``readings`` were made on the setup ``read_on``."""
    unscored = Counter(str(r["outcome"]) for h, r in stored.items() if h not in houses)
    base = names[0]
    setups: dict[str, Any] = {}
    for name in names:
        rows = {h: by[name] for h, by in houses.items()}
        outcomes = Counter(r["outcome"] for r in rows.values()) + unscored
        drafted = sorted(h for h, r in rows.items() if r["labels"])
        entry: dict[str, Any] = {
            "outcomes": dict(sorted(outcomes.items())),
            "rows": {
                label: sum(label in r["labels"] for r in rows.values()) for label in lc.LABELS
            },
            "houses_with_a_draft": len(drafted),
            "roof_surface": roof_surface(rows),
            "changed_from_baseline": sorted(
                h
                for h, r in rows.items()
                if any(r[k] != houses[h][base][k] for k in ("labels", "quantities"))
            ),
        }
        if readings is not None:
            by_reading: dict[str, list[str]] = {k: [] for k in (*READINGS, "changed")}
            for h in drafted:
                read = None if read_on is None else houses[h].get(read_on)
                by_reading[reading_of(h, rows[h], read, readings)].append(h)
            entry["drafts_by_reading"] = by_reading
            entry["read_fits_and_lost"] = sorted(
                h
                for h, r in rows.items()
                if readings.get(h) == "fits"
                and houses[h][base]["labels"]
                and r["labels"] != houses[h][base]["labels"]
            )
        setups[name] = entry
    return {"asked": len(stored), "scored": len(houses), "baseline": base, "setups": setups}


def rule_table(
    rows: Mapping[str, Mapping[str, Any]], readings: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Candidate size rules on one setup's drafts: how many drafts of each reading a rule
    would refuse. A house with no footprint on record is never refused."""
    drafted = {h: r for h, r in rows.items() if r["labels"]}

    def tally(rule: str, refused: Sequence[str]) -> dict[str, Any]:
        counts = Counter(readings.get(h, "unread") for h in refused)
        return {"rule": rule, "refused": len(refused), **{k: counts.get(k, 0) for k in READINGS}}

    table = [
        tally(
            f"roof {lo:g} to {hi:g} times the footprint",
            [
                h
                for h, r in drafted.items()
                if "size_ratio" in r and not lo <= r["size_ratio"] <= hi
            ],
        )
        for lo, hi in RANGES
    ]
    table += [
        tally(
            f"overlap at least {floor:g}",
            [h for h, r in drafted.items() if "overlap" in r and r["overlap"] < floor],
        )
        for floor in OVERLAPS
    ]
    lo, hi = RANGES[0]
    table += [
        tally(
            f"roof {lo:g} to {hi:g} times and overlap at least {floor:g}",
            [
                h
                for h, r in drafted.items()
                if ("size_ratio" in r and not lo <= r["size_ratio"] <= hi)
                or ("overlap" in r and r["overlap"] < floor)
            ],
        )
        for floor in OVERLAPS[:3]
    ]
    return table


def of_all(doc: Mapping[str, Any], name: str) -> dict[str, int]:
    """Section 130's table for one setup: of every house asked that has a dwelling, what a
    study gets (a draft not read counts with the drafts that follow the roof, as there)."""
    entry = doc["setups"][name]
    by = entry.get("drafts_by_reading", {})
    outcomes = entry["outcomes"]
    return {
        "follows": len(by.get("fits", [])) + len(by.get("unread", [])),
        "wrong": len(by.get("wrong", [])),
        "unclear": len(by.get("unclear", [])),
        "changed, not read": len(by.get("changed", [])),
        "refused": outcomes.get("refused", 0),
        "no lidar": outcomes.get("no_points", 0) + outcomes.get("no_project", 0),
    }


def markdown(doc: Mapping[str, Any], what: Mapping[str, str]) -> str:
    setups = doc["setups"]
    names = list(setups)
    kinds = sorted({k for name in names for k in setups[name]["outcomes"]})
    lines = [
        "# Coverage houses under product setups, side by side",
        "",
        f"{doc['scored']} houses with points scored under each setup, of {doc['asked']} asked. "
        f"Baseline: {doc['baseline']}.",
        "",
        *(f"- **{name}**: {what[name]}" for name in names),
        "",
    ]
    lines += lc._table(
        ["Setup", *kinds, "siding", "roof", "gutter", "changed from the baseline"],
        (
            [
                name,
                *(str(setups[name]["outcomes"].get(k, 0)) for k in kinds),
                *(str(setups[name]["rows"][label]) for label in lc.LABELS),
                str(len(setups[name]["changed_from_baseline"])),
            ]
            for name in names
        ),
    )
    if "drafts_by_reading" in setups[names[0]]:
        keys = list(of_all(doc, names[0]))
        lines += lc._table(
            ["Of every house", *names],
            ([key, *(str(of_all(doc, name)[key]) for name in names)] for key in keys),
        )
        lines += lc._table(
            ["Setup", "read as fitting, and no longer drafted as in the baseline"],
            ([name, ", ".join(setups[name]["read_fits_and_lost"]) or "none"] for name in names),
        )
    lines += lc._table(
        [
            "Setup",
            "roofs drafted",
            "roof row / plan area, median",
            "90th percentile",
            "largest",
            "over 1.41 (45 degrees)",
            "over 2 (60 degrees)",
            "roofs with a plane over 60 degrees",
            "roof drafted, m2",
            "its plan, m2",
        ],
        (
            [
                name,
                str(rs["roofs"]),
                str(rs["median"]),
                str(rs["p90"]),
                str(rs["max"]),
                str(len(rs["over_1_41"])),
                str(len(rs["over_2"])),
                str(len(rs["steep"])),
                f"{rs['area_m2']:,.0f}",
                f"{rs['plan_m2']:,.0f}",
            ]
            for name in names
            for rs in [setups[name]["roof_surface"]]
        ),
    )
    for name in names[1:]:
        changed = setups[name]["changed_from_baseline"]
        lines.append(f"{name}: changed {', '.join(changed) or 'none'}")
    if "rules" in doc:
        lines += ["", f"Candidate size rules on the drafts of {doc['rules_on']}:", ""]
        lines += lc._table(
            ["Rule", "refused", *READINGS],
            ([r["rule"], str(r["refused"]), *(str(r[k]) for k in READINGS)] for r in doc["rules"]),
        )
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ the run


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.lidar_setups")
    parser.add_argument("--from", dest="source", type=Path, required=True, help="a coverage run")
    parser.add_argument("--out", type=Path, required=True, help="a new folder for this run")
    parser.add_argument("--setups", required=True, help="names, comma-separated; baseline first")
    parser.add_argument(
        "--structures", help="'fetch' (the product's reader, kept in --out) or a kept file"
    )
    parser.add_argument("--readings", type=Path, action="append", default=[])
    parser.add_argument("--read-on", help="the setup the readings were made on")
    parser.add_argument("--rules-on", help="the setup whose drafts the candidate rules score")
    parser.add_argument("--interval-s", type=float, default=1.0)
    args = parser.parse_args(argv)
    args.names = [n.strip() for n in args.setups.split(",") if n.strip()]
    unknown = [n for n in (*args.names, args.read_on, args.rules_on) if n and n not in SETUPS]
    if unknown or not args.names:
        parser.error(f"unknown setup {unknown}; known: {', '.join(SETUPS)}")
    for name in (args.read_on, args.rules_on):
        if name and name not in args.names:
            parser.error(f"{name} is not among --setups")
    if args.out.resolve() == args.source.resolve():
        parser.error("--out must be a new folder: a run's record replaces the one there")
    return args


def load_readings(paths: Sequence[Path]) -> dict[str, str] | None:
    """Later files replace earlier ones house by house (a draft read again)."""
    if not paths:
        return None
    out: dict[str, str] = {}
    for path in paths:
        out.update({h: str(v["reading"]) for h, v in lc._read(path)["houses"].items()})
    return out


async def run(args: argparse.Namespace) -> int:
    out: Path = args.out
    source: Path = args.source
    rec = record.EvalRun.begin(
        out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    setups = [SETUPS[n] for n in args.names]
    stored = {
        p.parent.name: lc._read(p) for p in sorted((source / "houses").glob("h*/result.json"))
    }
    cached = [h for h in stored if (source / "houses" / h / "points.npz").is_file()]
    pins = {}
    for name in cached:
        house = lc._read(source / "houses" / name / "house.json")
        pins[name] = (float(house["pin"][0]), float(house["pin"][1]))
    kept: dict[str, dict[str, Any] | None] = {}
    if args.structures == "fetch":
        path = out / "structures.json"
        kept = lc._read(path) if path.is_file() else {}
        missing = {h: p for h, p in pins.items() if h not in kept}
        if missing:
            client = PoliteClient(host_interval_s=args.interval_s)
            try:
                kept.update(await fetch_structures(client, missing))
            finally:
                await client.aclose()
            lc._write(path, kept)
    elif args.structures:
        kept = lc._read(Path(args.structures))
    houses: dict[str, dict[str, dict[str, Any]]] = {}
    for name in cached:
        houses[name] = {}
        for read in ("first", "newer"):
            wanted = [s for s in setups if s.read == read]
            if not wanted:
                continue
            sub = source / "houses" / name
            if read == "newer" and (sub / "newer" / "points.npz").is_file():
                sub = sub / "newer"
            meta = lc._read(sub / "points.json")
            rows = score(
                measure_points.load_points(sub),
                pins[name],
                meta["box_lonlat"],
                wanted,
                project=meta.get("project"),
                structure=kept.get(name),
            )
            houses[name].update(rows)
        last = houses[name][args.names[-1]]
        rec.case(
            name,
            "passed" if last["labels"] else "failed",
            detail={n: houses[name][n]["labels"] for n in args.names},
        )
    readings = load_readings(args.readings)
    doc = summarize(houses, stored, args.names, readings=readings, read_on=args.read_on)
    doc["structures"] = {
        "asked": len(pins) if args.structures else 0,
        "found": sum(1 for h in pins if kept.get(h) is not None),
        "none_on_record": sum(1 for h in pins if h in kept and kept[h] is None),
        "source_failed": sum(1 for h in pins if args.structures and h not in kept),
    }
    if args.rules_on and readings is not None:
        doc["rules_on"] = args.rules_on
        doc["rules"] = rule_table({h: by[args.rules_on] for h, by in houses.items()}, readings)
    lc._write(out / "setups.json", {"summary": doc, "houses": houses})
    text = markdown(doc, {n: SETUPS[n].what for n in args.names})
    (out / "setups.md").write_text(text, encoding="utf-8")
    print(text)
    rec.finish({"houses": len(houses), "setups": len(args.names)})
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
