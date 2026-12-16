"""``python -m evals.outside_views``: one outside item seen in several outside photo groups
(EVAL_REPORT 121).

Section 123 counts an opening once across the wall (inside or outside). What it leaves is the
overlap between outside views: two outside groups show part of the same wall, so the sum of
the outside groups is over what the property has, and the stored readings that reconcile
every outside photograph as one group are under it. This harness puts every way of getting
the outside count on one scale, the truth's range, from files alone. No model, no paid call,
nothing written to a study.

What it reads:

``NAME=PATH`` (positional)
    A recorded study's export (``rev-<n>.json``) or rows file, a revision before any row was
    merged. Its outside rows give three counts per label with no model: the **sum of the
    outside groups** (what ``COUNTED_ITEMS=once`` prices from outside today), the **largest
    outside group** (the floor: one view cannot show more than the property has), and the
    **elevation views only** (:func:`is_elevation_view`: the groups whose names are a side of
    the building, an estimator's elevation-by-elevation take-off; a group named for a meter,
    a sign or a drive is a detail view of a wall the elevations already show).
``--boxes FILE``
    The verified per-photo boxes (``detection_boxes_v<n>.json``): the same three counts when
    every photograph is counted perfectly, which separates the overlap from the per-photo
    counting error. Photographs are grouped by file name as the pipeline groups them
    (:func:`basis.vision.rooms.name_hint`); ``--outside-files`` says which are outside.
``--reading NAME=DIR``
    A run directory of ``evals.predict_rooms``, ``evals.replay_rooms`` or
    ``evals.predict_multiview`` (``room_inventory.json``, and ``room_raw.jsonl``,
    ``run.json``, ``llm_calls.jsonl`` when present) in which the outside photographs are one
    group (``--outside-rooms``): the count per repeat as the run merged it, and, when the
    group was split over several calls (a group of more than ten photographs is two calls
    whose merged count is the larger, :func:`basis.vision.reconcile.merge_calls`), the count
    **with the slices added**. Cost, tokens and seconds per repeat come from the run's own
    record; a run that kept none says so.

Per label and way: the count (the range over runs or repeats), how far it is outside the
truth's range in percent of the bound it passed (0 inside), and in how many runs or repeats
it is inside. With recorded runs given, a reading is also shown as it would be priced under
``COUNTED_ITEMS=once``: an opening on its larger side, with the runs' inside counts.

Usage (from ``backEnd/``)::

    uv run python -m evals.outside_views --dry-run
    uv run python -m evals.outside_views --truth ~/basis-eval-data/labels/counted_items_v1.json \\
        --boxes ~/basis-eval-data/detection_boxes_v1.json --outside-files 01-13 \\
        --reading prod=PATH/rooms_split_luna_sonnet_prod --outside-rooms x_property_front,x_shed \\
        --out DIR  run4=PATH/rev-1.json ...
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from basis.domain import counted_items as ci
from basis.domain.takeoffs import takeoff_key
from basis.vision.rooms import name_hint
from evals import record
from evals.counted_items import CountedRow, counted_rows, over_under

COMPONENT: Final = "outside_views"
VERSION: Final = "v1"

SUM: Final = "sum of the outside groups"
LARGEST: Final = "largest outside group"
ELEVATIONS: Final = "elevation views only"
RULES: Final[tuple[str, ...]] = (SUM, LARGEST, ELEVATIONS)

MERGED: Final = "as the run merged it"
SLICES_ADDED: Final = "slices added"

# A group named for a side of the building. Whole words, so "Parking Lot" (no side) and
# "Sideboard" are not elevations and "Property Left Side" is.
_ELEVATION_WORD: Final = re.compile(
    r"(?<![a-z])(front|rear|back|left|right|side|elevation|north|south|east|west)(?![a-z])",
    re.IGNORECASE,
)


def is_elevation_view(group: str) -> bool:
    """Whether a photo group's name says it is a view of one side of the building ("Property
    Front", "Rear Elevation", "x_property_left_side") rather than of a thing on the site
    ("Gas Meter", "Signage", "Parking Lot")."""
    return _ELEVATION_WORD.search(group.replace("_", " ")) is not None


def rule_counts(by_group: Mapping[str, int]) -> dict[str, int]:
    """One label's outside count under each no-model rule, from its count per outside
    group."""
    values = list(by_group.values())
    return {
        SUM: sum(values),
        LARGEST: max(values, default=0),
        ELEVATIONS: sum(n for group, n in by_group.items() if is_elevation_view(group)),
    }


def priced(key: str, outside: int, inside: int) -> int:
    """The units ``COUNTED_ITEMS=once`` prices for a label counted ``outside`` and
    ``inside``: an opening on its larger side, anything else on both."""
    return max(outside, inside) if key in ci.OPENINGS else outside + inside


@dataclass(frozen=True, slots=True)
class RunCounts:
    """One recorded run: per label, the count per outside group and the inside sum."""

    outside: dict[str, dict[str, int]]
    inside: dict[str, int]


def run_counts(rows: Sequence[CountedRow]) -> RunCounts:
    """The counted rows of a run split by side. A row in no room or a room of no type has no
    side and is left out, as the rule of section 123 leaves it alone."""
    outside: dict[str, dict[str, int]] = {}
    inside: dict[str, int] = {}
    for row in rows:
        if row.side == "outside":
            groups = outside.setdefault(row.key, {})
            groups[row.group] = groups.get(row.group, 0) + row.count
        elif row.side == "inside":
            inside[row.key] = inside.get(row.key, 0) + row.count
    return RunCounts(outside=outside, inside=inside)


def box_counts(
    document: Mapping[str, Any], outside_files: frozenset[str], keys: frozenset[str]
) -> dict[str, dict[str, int]]:
    """Per label, the verified boxes per outside photo group (the photographs grouped by
    file name). Only labels the file says were verified on a photograph are counted on it."""
    out: dict[str, dict[str, int]] = {}
    for image in document.get("images") or []:
        file = str(image.get("file") or "")
        if file not in outside_files:
            continue
        group = name_hint(file).room_id
        verified = {takeoff_key(str(v)) for v in image.get("verified") or []}
        for box in image.get("boxes") or []:
            key = takeoff_key(str(box.get("label")))
            if key in keys and key in verified:
                groups = out.setdefault(key, {})
                groups[group] = groups.get(group, 0) + 1
    return out


def files_in_range(files: Sequence[str], spec: str) -> frozenset[str]:
    """The files whose leading index is in ``spec`` (``"01-13"`` or ``"1,2,5-7"``), or that
    are named in it."""
    wanted: set[int] = set()
    names: set[str] = set()
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if match is None:
            names.add(part)
            continue
        low = int(match.group(1))
        wanted.update(range(low, int(match.group(2) or low) + 1))
    out = set()
    for file in files:
        index = re.match(r"(\d+)", file)
        if file in names or (index is not None and int(index.group(1)) in wanted):
            out.add(file)
    return frozenset(out)


# --------------------------------------------------------------------------- readings


@dataclass(slots=True)
class Reading:
    """A run directory in which the outside photographs are one group: per repeat and label,
    the merged count and, when the group took several calls, the calls' counts added."""

    name: str
    repeats: list[dict[str, int]] = field(default_factory=list)
    slices: list[dict[str, list[int]]] = field(default_factory=list)
    inside: list[dict[str, int]] = field(default_factory=list)
    split: bool = False
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    seconds: float | None = None
    calls: int | None = None
    models: list[str] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)

    def slices_added(self) -> list[dict[str, int]]:
        """Per repeat, each label's per-call counts added (the calls of every outside
        room); empty when no outside room took more than one call."""
        if not self.split:
            return []
        return [{key: sum(values) for key, values in rep.items()} for rep in self.slices]


def _repeats(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, Mapping):
        return []
    repeats = value.get("repeats")
    return list(repeats) if isinstance(repeats, list) else [value]


def _label_counts(objects: Any, keys: frozenset[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for obj in objects if isinstance(objects, list) else []:
        if not isinstance(obj, Mapping):
            continue
        key = takeoff_key(str(obj.get("label")))
        count = obj.get("count")
        if key in keys and isinstance(count, int) and not isinstance(count, bool):
            counts[key] = counts.get(key, 0) + count
    return counts


def read_reading(
    name: str, directory: Path, outside_rooms: frozenset[str], keys: frozenset[str]
) -> Reading:
    """A run directory's outside counts per repeat. ``room_inventory.json`` is required; the
    slices come from ``room_raw.jsonl`` (each call's own answer), the cost and tokens from
    ``llm_calls.jsonl``, else ``run.json``'s ``spent_usd``."""
    prediction = json.loads((directory / "room_inventory.json").read_text(encoding="utf-8"))
    reading = Reading(name=name)
    rooms = {room: _repeats(value) for room, value in prediction.items()}
    for i in range(max((len(reps) for reps in rooms.values()), default=0)):
        outside: dict[str, int] = dict.fromkeys(sorted(keys), 0)
        inside: dict[str, int] = dict.fromkeys(sorted(keys), 0)
        for room, reps in rooms.items():
            if i >= len(reps):
                continue
            side = outside if room in outside_rooms else inside
            for label, count in reps[i].items():
                key = takeoff_key(str(label))
                if key in keys and isinstance(count, int) and not isinstance(count, bool):
                    side[key] += count
        reading.repeats.append(outside)
        reading.inside.append(inside)
    raw = directory / "room_raw.jsonl"
    if raw.is_file():
        per_repeat: dict[int, dict[str, list[int]]] = {}
        for line in raw.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("room_id") not in outside_rooms:
                continue
            calls = [c for c in entry.get("calls") or [] if isinstance(c, Mapping)]
            answers = [
                c["response"].get("objects")
                for c in calls
                if isinstance(c.get("response"), Mapping)
            ]
            if len(answers) != len(calls) or not answers:
                # A call with no stored answer: the slices cannot be added honestly; the
                # room's merged objects stand in as one slice.
                answers = [entry.get("objects")]
            rep = per_repeat.setdefault(int(entry.get("repeat") or 1), {})
            for objects in answers:
                counts = _label_counts(objects, keys)
                for key in keys:
                    rep.setdefault(key, [])
                    rep[key].append(counts.get(key, 0))
            reading.split = reading.split or len(answers) > 1
        reading.slices = [per_repeat[r] for r in sorted(per_repeat)]
    run_file = directory / "run.json"
    if run_file.is_file():
        run = json.loads(run_file.read_text(encoding="utf-8"))
        spent = run.get("spent_usd")
        reading.cost_usd = float(spent) if isinstance(spent, int | float) else None
        reading.models = [str(m) for m in run.get("models_reported") or []]
        named = run.get("prompts")
        if isinstance(named, Mapping):
            reading.prompts = sorted(str(v) for v in named.values() if v)
        elif run.get("prompt"):
            reading.prompts = [str(run["prompt"])]
    # The calls that reached a model: a failed attempt with no usage reported is a row since
    # EVAL_REPORT 168 (developer_only, cost 0) and is not one.
    ledger = [r for r in record.read_ledger(directory) if not r.get("developer_only")]
    if ledger:
        reading.calls = len(ledger)
        reading.cost_usd = round(sum(float(r.get("cost_usd") or 0) for r in ledger), 6)
        reading.input_tokens = sum(int(r.get("input_tokens") or 0) for r in ledger)
        reading.output_tokens = sum(int(r.get("output_tokens") or 0) for r in ledger)
        latencies = [float(r["latency_ms"]) for r in ledger if r.get("latency_ms") is not None]
        reading.seconds = round(sum(latencies) / 1000, 1) if latencies else None
    return reading


# --------------------------------------------------------------------------- tables


def _span(values: Sequence[float | int], suffix: str = "") -> str:
    if not values:
        return ""
    lo, hi = min(values), max(values)

    def f(v: float | int) -> str:
        return f"{v:+g}" if suffix == "%" and v else f"{v:g}"

    return f"{f(lo)}{suffix}" if lo == hi else f"{f(lo)} to {f(hi)}{suffix}"


def line(
    key: str, source: str, way: str, counts: Sequence[int], entry: Mapping[str, Any]
) -> dict[str, Any]:
    """One row of the table: a label's counts under one way, against the truth's range."""
    off = [over_under(n, entry) for n in counts]
    return {
        "label": key,
        "source": source,
        "way": way,
        "counts": list(counts),
        "outside_range_pct": off,
        "inside": sum(1 for v in off if v == 0),
        "of": len(off),
    }


def table(
    truth: Mapping[str, Any],
    runs: Mapping[str, RunCounts],
    boxes: Mapping[str, Mapping[str, int]],
    readings: Sequence[Reading],
) -> list[dict[str, Any]]:
    """Every way of counting, per label: the recorded runs' three rules as counted outside
    and as priced, the verified boxes' three rules, and each reading merged and with its
    slices added (and as priced with the runs' inside counts when runs are given)."""
    lines: list[dict[str, Any]] = []
    for key, entry in (truth.get("labels") or {}).items():
        if runs:
            for rule in RULES:
                outside = [rule_counts(r.outside.get(key, {}))[rule] for r in runs.values()]
                lines.append(line(key, "recorded runs, outside", rule, outside, entry))
                lines.append(
                    line(
                        key,
                        "recorded runs, priced",
                        rule,
                        [
                            priced(key, n, r.inside.get(key, 0))
                            for n, r in zip(outside, runs.values(), strict=True)
                        ],
                        entry,
                    )
                )
        if key in boxes:
            for rule in RULES:
                lines.append(
                    line(key, "verified boxes", rule, [rule_counts(boxes[key])[rule]], entry)
                )
        for reading in readings:
            ways = [(MERGED, [rep.get(key, 0) for rep in reading.repeats])]
            added = reading.slices_added()
            if added:
                ways.append((SLICES_ADDED, [rep.get(key, 0) for rep in added]))
            for way, counts in ways:
                lines.append(line(key, f"reading {reading.name}, outside", way, counts, entry))
                insides = [r.inside.get(key, 0) for r in runs.values()]
                if insides:
                    lines.append(
                        line(
                            key,
                            f"reading {reading.name}, priced",
                            way,
                            [priced(key, n, i) for n in counts for i in insides],
                            entry,
                        )
                    )
    return lines


def markdown(lines: Sequence[Mapping[str, Any]], truth: Mapping[str, Any]) -> str:
    head = "| Label (the property has) | From | Way | Count | Outside the range | Inside it |"
    out = [head, "|---|---|---|---|---|---|"]
    last = None
    for row in lines:
        key = row["label"]
        entry = truth["labels"][key]
        low, high = int(entry["low"]), int(entry["high"])
        has = str(low) if low == high else f"{low} to {high}"
        out.append(
            f"| {f'{key} ({has})' if key != last else ''} | {row['source']} | {row['way']} "
            f"| {_span(row['counts'])} | {_span(row['outside_range_pct'], '%')} "
            f"| {row['inside']} of {row['of']} |"
        )
        last = key
    return "\n".join(out)


def markdown_readings(readings: Sequence[Reading]) -> str:
    """What each reading cost, as its own record says (blank where it kept none)."""

    def cell(value: Any, fmt: str = "{}") -> str:
        return "not recorded" if value is None else fmt.format(value)

    out = [
        "| Reading | Models | Prompts | Repeats | Calls | Cost, all repeats | Tokens in / out "
        "| Seconds, all calls |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in readings:
        tokens = (
            "not recorded" if r.input_tokens is None else f"{r.input_tokens} / {r.output_tokens}"
        )
        out.append(
            f"| {r.name} | {', '.join(r.models) or 'not recorded'} "
            f"| {', '.join(r.prompts) or 'not recorded'} | {len(r.repeats)} | {cell(r.calls)} "
            f"| {cell(r.cost_usd, '${:.4f}')} | {tokens} | {cell(r.seconds)} |"
        )
    return "\n".join(out)


# --------------------------------------------------------------------------- command


def synthetic() -> tuple[dict[str, Any], dict[str, RunCounts], dict[str, dict[str, int]]]:
    """A made-up house whose answers can be worked out by hand: 10 windows (4 front, 2 on
    each other side), the front's seen again from the drive and one beside the meter."""
    truth = {"labels": {"window": {"count": 10, "low": 10, "high": 10}}}
    groups = {"Front": 4, "Left Side": 2, "Right Side": 2, "Rear": 2, "Driveway": 4, "Meter": 1}
    runs = {"made_up": RunCounts(outside={"window": groups}, inside={"window": 9})}
    return truth, runs, {"window": dict(groups)}


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.outside_views", description=__doc__)
    parser.add_argument("runs", nargs="*", help="NAME=PATH of an export or a rows file")
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--boxes", type=Path, help="the verified per-photo boxes")
    parser.add_argument(
        "--outside-files", default="", help='which box files are outside: "01-13" or names'
    )
    parser.add_argument("--reading", action="append", default=[], help="NAME=DIR of a run")
    parser.add_argument(
        "--outside-rooms", default="", help="comma-separated outside room ids of the readings"
    )
    parser.add_argument("--out", type=Path, help="the run record's directory")
    parser.add_argument("--dry-run", action="store_true", help="the made-up house")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    rec = (
        record.EvalRun.begin(
            args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
        )
        if args.out is not None
        else None
    )
    readings: list[Reading] = []
    if args.dry_run:
        truth, runs, boxes = synthetic()
    else:
        if args.truth is None or not (args.runs or args.boxes or args.reading):
            print("give --truth and runs, --boxes or --reading; or --dry-run", file=sys.stderr)
            return 2
        truth = json.loads(args.truth.read_text(encoding="utf-8"))
        if rec is not None:
            rec.dataset(args.truth)
        keys = frozenset(truth.get("labels") or {})
        runs = {}
        for spec in args.runs:
            name, _, path = spec.partition("=")
            if rec is not None:
                rec.input(name, Path(path))
            runs[name] = run_counts(counted_rows(json.loads(Path(path).read_text()), keys))
        boxes = {}
        if args.boxes is not None:
            if rec is not None:
                rec.dataset(args.boxes)
            document = json.loads(args.boxes.read_text(encoding="utf-8"))
            files = [str(i.get("file") or "") for i in document.get("images") or []]
            boxes = box_counts(document, files_in_range(files, args.outside_files), keys)
        outside_rooms = frozenset(r for r in args.outside_rooms.split(",") if r)
        for spec in args.reading:
            name, _, path = spec.partition("=")
            if rec is not None:
                rec.input(f"reading:{name}", Path(path) / "room_inventory.json")
            readings.append(read_reading(name, Path(path), outside_rooms, keys))
    lines = table(truth, runs, boxes, readings)
    print(markdown(lines, truth))
    if readings:
        print("\n" + markdown_readings(readings))
    if rec is not None:
        for key in sorted(truth.get("labels") or {}):
            rec.case(key, "passed", kind="label")
        rec.finish(
            {
                "lines": lines,
                "runs": {
                    name: {"outside": r.outside, "inside": r.inside} for name, r in runs.items()
                },
                "boxes": boxes,
                "readings": [
                    {
                        "name": r.name,
                        "repeats": r.repeats,
                        "slices": r.slices,
                        "cost_usd": r.cost_usd,
                        "input_tokens": r.input_tokens,
                        "output_tokens": r.output_tokens,
                        "seconds": r.seconds,
                        "calls": r.calls,
                        "models": r.models,
                        "prompts": r.prompts,
                    }
                    for r in readings
                ],
            }
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
