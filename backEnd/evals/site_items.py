"""``python -m evals.site_items``: one site item in several photo groups (EVAL_REPORT 119).

Counts, on recorded studies, how many rows each site label has and how many items they are,
then replays each rule of :mod:`basis.domain.site_items` on the same rows and scores what an
engineer would still have to do. No model, no paid call, nothing written to a study.

Input: study exports (``rev-<n>.json``, ``basis-export/2``) or a rows file of the same
``assets`` shape (a revision that was never exported, dumped from its database by a private
script). Every file must be a revision **before** an engineer merged or removed rows, or the
duplicates are already gone. Truth: a private label file (``site_items_v<n>.json``) that says,
for the property, which photo groups show which physical item of each label and how many
lines the engineer's own schedule carries::

    {"version": 1,
     "labels": {"driveway": {"schedule_lines": 1, "items": {"drive": ["*"]}},
                "concrete_pad": {"schedule_lines": 1,
                                 "items": {"slab": ["Shed"], "pad": ["*"]}}}}

``items`` maps an item to the photo groups (the export's ``room_name``) that show it; ``"*"``
takes every group not named elsewhere. A label absent from the file is reported and not
scored.

The alternatives, on the same rows:

``removal``
    Before the setting (``SITE_ITEMS=per_group``): every row stands; the engineer measures
    one row of an item and removes the others, each with a reason. A removed row's
    photograph loses its link to the line.
``suggest``
    ``SITE_ITEMS=suggest`` (the default): Basis names the row each other row is probably the
    same item as; the engineer confirms each (``same_item_as``) or declines (``own_item``).
``once``
    ``SITE_ITEMS=once``: the labels in ``ONCE`` fold on their first row, each fold flagged;
    the labels in ``SUGGESTED`` are suggested.
``once by material``
    The same, keyed by label and material: an asphalt and a concrete driveway stay apart.
    Not shipped; measured because material is what the cost of a site row depends on.

Per label and alternative, summed over the runs: the rows waiting for the engineer when the
assets review opens (each a row the report is withheld for), the engineer's actions to reach
the true items (removals, confirmations, splits and merges), the wrong merges Basis made by
itself (two different items on one row, each needing a split), and the photo groups whose
link to the line is lost.

Usage (from ``backEnd/``)::

    uv run python -m evals.site_items --dry-run
    uv run python -m evals.site_items --truth ~/basis-eval-data/labels/site_items_v1.json \\
        --out DIR  run4=PATH/rev-1.json run5=PATH/rev-1.json ...
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from basis.domain import site_items
from basis.domain.takeoffs import takeoff_key
from evals import record

COMPONENT: Final = "site_items"
VERSION: Final = "v1"
ALTERNATIVES: Final[tuple[str, ...]] = ("removal", "suggest", "once", "once by material")
EXTERIOR: Final = frozenset({"exterior", "parking"})


@dataclass(frozen=True, slots=True)
class SiteRow:
    """A site row of one run: its label's takeoff key, its photo group and material."""

    id: uuid.UUID
    key: str
    group: str
    material: str


def site_rows(document: Mapping[str, Any]) -> list[SiteRow]:
    """The component rows of an export whose label is a site label, in the export's order."""
    out: list[SiteRow] = []
    for asset in document.get("assets") or []:
        label = asset.get("label")
        if not isinstance(label, str) or asset.get("component_id") is None:
            continue
        key = takeoff_key(label)
        if key not in site_items.SITE_LABELS:
            continue
        out.append(
            SiteRow(
                id=uuid.UUID(str(asset["id"])),
                key=key,
                group=str(asset.get("room_name") or ""),
                material=str(asset.get("material") or "unknown"),
            )
        )
    return out


def already_merged(document: Mapping[str, Any]) -> bool:
    """Whether the revision already carries a shared item (it was built with the rule on, or
    an engineer linked rows): its duplicates would be undercounted."""
    return any(
        site_items.applied_from_inputs(a.get("takeoff_inputs")) is not None
        for a in document.get("assets") or []
    )


def item_of(truth: Mapping[str, Any], key: str, group: str) -> str | None:
    """The physical item a photo group's row of ``key`` is, by the truth file; None when the
    label is not in it."""
    entry = (truth.get("labels") or {}).get(key)
    if not isinstance(entry, Mapping):
        return None
    rest: str | None = None
    for item, groups in (entry.get("items") or {}).items():
        if group in groups:
            return str(item)
        if "*" in groups:
            rest = str(item)
    return rest


@dataclass(frozen=True, slots=True)
class Score:
    """One label of one run under one alternative."""

    rows: int
    items: int  # physical items among the rows (truth)
    waiting: int  # rows waiting for the engineer when the review opens
    actions: int  # removals, confirmations, splits and merges to reach the true items
    wrong_merges: int  # rows Basis folded onto a row that is another item
    links_lost: int  # photo groups whose row is gone from the schedule


def folded(
    rows: Sequence[SiteRow], mode: site_items.Mode, *, by_material: bool = False
) -> dict[uuid.UUID, uuid.UUID]:
    """``{row: the row Basis folds it onto}`` under ``mode``. ``by_material``: the harness's
    variant, the rule applied within each material of the label."""
    groups: dict[str, list[SiteRow]] = {}
    for r in rows:
        groups.setdefault(r.material if by_material else "", []).append(r)
    out: dict[uuid.UUID, uuid.UUID] = {}
    for group in groups.values():
        made = site_items.plan([site_items.Row(id=r.id, key=r.key) for r in group], mode)
        out.update({rid: m.host for rid, m in made.followers.items()})
    return out


def score(rows: Sequence[SiteRow], truth: Mapping[str, Any], alternative: str) -> Score:
    """Score the rows of one label of one run. ``rows`` all share a takeoff key the truth
    file has."""
    key = rows[0].key
    item = {r.id: item_of(truth, key, r.group) for r in rows}
    items = len(set(item.values()))
    n = len(rows)
    if alternative == "removal":
        # One row per item is kept and measured; every other row is removed.
        return Score(n, items, n, n - items, 0, n - items)
    mode: site_items.Mode = "suggest" if alternative == "suggest" else "once"
    followers = folded(rows, mode, by_material=alternative == "once by material")
    wrong = sum(item[rid] != item[host] for rid, host in followers.items())
    # A wrong merge is split (one action). The lines are then the rows Basis did not fold and
    # the split rows; every line beyond one per item is merged by hand (one action: the
    # engineer's same_item_as, which under ``suggest`` is confirming the suggestion).
    lines = [r.id for r in rows if r.id not in followers or item[r.id] != item[followers[r.id]]]
    merges = len(lines) - len({item[i] for i in lines})
    return Score(n, items, n - len(followers), wrong + merges, wrong, 0)


def table(
    runs: Mapping[str, Sequence[SiteRow]], truth: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """One row per label: the counts over the runs and each alternative's totals; and the
    labels seen with no truth."""
    by_label: dict[str, dict[str, list[SiteRow]]] = {}
    for name, rows in runs.items():
        for r in rows:
            by_label.setdefault(r.key, {}).setdefault(name, []).append(r)
    out: list[dict[str, Any]] = []
    unlabelled: list[str] = []
    for key in sorted(by_label):
        per_run = by_label[key]
        entry = (truth.get("labels") or {}).get(key)
        if not isinstance(entry, Mapping):
            unlabelled.append(key)
            continue
        counts = [len(v) for v in per_run.values()]
        rule = "once" if key in site_items.ONCE else "suggested"
        line: dict[str, Any] = {
            "label": key,
            "rule": rule,
            "runs": len(per_run),
            "rows": sum(counts),
            "rows per run": f"{min(counts)} to {max(counts)}"
            if min(counts) != max(counts)
            else str(counts[0]),
            "engineer's lines": entry.get("schedule_lines"),
        }
        for alternative in ALTERNATIVES:
            scores = [score(v, truth, alternative) for v in per_run.values()]
            if alternative == ALTERNATIVES[0]:
                line["items"] = sum(s.items for s in scores)
            line[alternative] = {
                "waiting": sum(s.waiting for s in scores),
                "actions": sum(s.actions for s in scores),
                "wrong_merges": sum(s.wrong_merges for s in scores),
                "links_lost": sum(s.links_lost for s in scores),
            }
        out.append(line)
    return out, unlabelled


def schedule_truth(truth: Mapping[str, Any]) -> dict[str, Any]:
    """The truth read as the engineer's schedule: every row of a label the schedule carries
    as one line is that line (the labels it has no single line for are left out)."""
    labels = {
        key: {"schedule_lines": 1, "items": {"line": ["*"]}}
        for key, entry in (truth.get("labels") or {}).items()
        if isinstance(entry, Mapping) and entry.get("schedule_lines") == 1
    }
    return {"version": truth.get("version"), "labels": labels}


def counted_in_several_groups(document: Mapping[str, Any]) -> Counter[str]:
    """Counted, priced labels that have a row in more than one exterior photo group: rows
    Basis cannot tell apart by label (the same air conditioner seen twice, or two), by label
    with the number of rows. Not scored: reported."""
    groups: dict[str, set[str]] = {}
    rows: Counter[str] = Counter()
    for asset in document.get("assets") or []:
        label = asset.get("label")
        if (
            not isinstance(label, str)
            or asset.get("component_id") is None
            or asset.get("room_type") not in EXTERIOR
            or asset.get("unit") != "EA"
            or asset.get("total") in (None, "0.00", 0)
            or takeoff_key(label) in site_items.SITE_LABELS
        ):
            continue
        groups.setdefault(label, set()).add(str(asset.get("room_name")))
        rows[label] += 1
    return Counter({label: rows[label] for label, g in groups.items() if len(g) > 1})


def markdown(lines: Sequence[Mapping[str, Any]]) -> str:
    head = [
        "label",
        "rule",
        "runs",
        "rows",
        "rows per run",
        "items",
        "engineer's lines",
        *[f"{a}: waiting / actions / wrong merges / links lost" for a in ALTERNATIVES],
    ]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for line in lines:
        cells = [str(line[k]) for k in head[:7]]
        for a in ALTERNATIVES:
            s = line[a]
            cells.append(
                f"{s['waiting']} / {s['actions']} / {s['wrong_merges']} / {s['links_lost']}"
            )
        out.append("| " + " | ".join(cells) + " |")
    total = [
        "all",
        "",
        "",
        str(sum(x["rows"] for x in lines)),
        "",
        str(sum(x["items"] for x in lines)),
        "",
    ]
    for a in ALTERNATIVES:
        total.append(
            " / ".join(
                str(sum(x[a][k] for x in lines))
                for k in ("waiting", "actions", "wrong_merges", "links_lost")
            )
        )
    out.append("| " + " | ".join(total) + " |")
    return "\n".join(out)


def synthetic() -> tuple[dict[str, list[SiteRow]], dict[str, Any]]:
    """Two made-up runs of a made-up property: one driveway seen from three groups, two
    fences (front and back), two patios, one porch seen twice."""

    def rows(spec: Sequence[tuple[str, str, str]]) -> list[SiteRow]:
        return [SiteRow(uuid.uuid4(), k, g, m) for k, g, m in spec]

    runs = {
        "a": rows(
            [
                ("driveway", "Street", "asphalt"),
                ("driveway", "Front", "concrete"),
                ("driveway", "Garage", "asphalt"),
                ("fence", "Front", "wood"),
                ("fence", "Back", "metal"),
                ("patio", "Back", "concrete"),
                ("patio", "Side", "concrete"),
                ("porch", "Front", "wood"),
                ("porch", "Street", "wood"),
            ]
        ),
        "b": rows(
            [
                ("driveway", "Street", "asphalt"),
                ("driveway", "Garage", "asphalt"),
                ("fence", "Back", "metal"),
                ("patio", "Back", "concrete"),
                ("porch", "Front", "wood"),
            ]
        ),
    }
    truth = {
        "version": 0,
        "labels": {
            "driveway": {"schedule_lines": 1, "items": {"drive": ["*"]}},
            "fence": {"schedule_lines": 1, "items": {"front": ["Front"], "back": ["*"]}},
            "patio": {"schedule_lines": 1, "items": {"back": ["Back"], "side": ["Side"]}},
            "porch": {"schedule_lines": 1, "items": {"porch": ["*"]}},
        },
    }
    return runs, truth


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.site_items", description=__doc__)
    parser.add_argument("runs", nargs="*", help="NAME=PATH of an export or a rows file")
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--out", type=Path, help="the run record's directory")
    parser.add_argument("--dry-run", action="store_true", help="the synthetic property")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    rec = (
        record.EvalRun.begin(
            args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
        )
        if args.out is not None
        else None
    )
    several: dict[str, Counter[str]] = {}
    if args.dry_run:
        runs, truth = synthetic()
    else:
        if args.truth is None or not args.runs:
            print("give --truth and at least one NAME=PATH, or --dry-run", file=sys.stderr)
            return 2
        truth = json.loads(args.truth.read_text())
        if rec is not None:
            rec.dataset(args.truth)
        runs = {}
        for spec in args.runs:
            name, _, path = spec.partition("=")
            document = json.loads(Path(path).read_text())
            if already_merged(document):
                print(f"{name}: rows already share an item; not a before revision", file=sys.stderr)
                return 2
            if rec is not None:
                rec.input(name, Path(path))
            runs[name] = site_rows(document)
            several[name] = counted_in_several_groups(document)
    lines, unlabelled = table(runs, truth)
    print("Scored against the physical items in the photographs:\n")
    print(markdown(lines))
    if unlabelled:
        print(f"\nno truth for: {', '.join(unlabelled)} (not scored)")
    by_schedule, _ = table(runs, schedule_truth(truth))
    print("\nScored against the engineer's schedule (one line per label it carries):\n")
    print(markdown(by_schedule))
    if several:
        print("\ncounted, priced labels with rows in more than one exterior group (rows per run):")
        labels = sorted({label for c in several.values() for label in c})
        for label in labels:
            print(f"  {label}: " + ", ".join(str(c.get(label, 0)) for c in several.values()))
    if rec is not None:
        for line in lines:
            rec.case(line["label"], "passed", kind="label")
        rec.finish(
            {
                "runs": {name: len(rows) for name, rows in runs.items()},
                "labels": lines,
                "labels_by_schedule": by_schedule,
                "unlabelled": unlabelled,
                "counted_in_several_groups": {k: dict(v) for k, v in several.items()},
            }
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
