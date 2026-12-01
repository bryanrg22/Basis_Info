"""``python -m evals.counted_items``: one counted item priced in several photo groups
(EVAL_REPORT 120).

Counts, on recorded studies, how many units each counted label is priced at and how many the
property has, then replays each rule of :mod:`basis.domain.counted_items` on the same rows.
No model, no paid call, nothing written to a study.

Input: study exports (``rev-<n>.json``, ``basis-export/2``) or a rows file of the same
``assets`` shape, each a revision **before** an engineer merged or removed rows. Truth: a
private label file (``counted_items_v<n>.json``) with, per label, the property's count and
the range the photographs allow, and for a label whose rows are single items, which photo
groups show which physical item::

    {"version": 1,
     "labels": {"window": {"count": 12, "low": 11, "high": 13},
                "ac_condenser": {"count": 1, "low": 1, "high": 1,
                                 "items": {"condenser": ["*"]}}}}

The alternatives, on the same rows (what is priced when the assets review opens):

``per group``
    Today (``COUNTED_ITEMS=per_group``): every row is priced on its own count.
``suggest``
    ``COUNTED_ITEMS=suggest``: nothing changes until the engineer confirms; the rows of an
    opening's uncounted side and the second and later rows of outside equipment are
    suggested. Scored with every suggestion confirmed (the best the engineer can reach by
    confirming alone).
``once``
    ``COUNTED_ITEMS=once`` (the default): an opening seen inside and outside is counted on
    the side that counts more; equipment is suggested, not folded.
``once, answered``
    ``once`` after the engineer answered every suggestion as the truth says: the rows that
    are the named row's physical item confirmed, the others declined.
``once, inside``
    Not shipped: an opening is counted from inside whenever it has rows on both sides.
``once, equipment folded``
    Not shipped: ``once``, and outside equipment is one item per property. Scored for the
    rows it folds onto a row that is another physical item.
``one outside group``
    Not built: every outside photograph reconciled as one group by the room step, then
    ``once``. Read from stored room-inventory predictions (``--one-group NAME=PATH`` with
    ``--outside-rooms``), which were made with the outside photographs as one room; counts
    only (the predictions carry no dollars; priced at the mean unit price of the runs).

Per label and alternative: the units priced (the range over the runs), how far that is over
the top or under the bottom of the truth's range in percent (0 inside it), and the dollars
priced beyond the truth's count as a percentage of the study's cost total. Percentages only:
no dollar figure is printed.

Usage (from ``backEnd/``)::

    uv run python -m evals.counted_items --dry-run
    uv run python -m evals.counted_items --truth ~/basis-eval-data/labels/counted_items_v1.json \\
        --out DIR  run4=PATH/rev-1.json ... \\
        --one-group prod=PATH/room_inventory.json --outside-rooms x_property_front,x_shed
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from basis.domain import counted_items as ci
from basis.domain.takeoffs import takeoff_key
from evals import record
from evals.site_items import item_of

COMPONENT: Final = "counted_items"
VERSION: Final = "v1"
ALTERNATIVES: Final[tuple[str, ...]] = (
    "per group",
    "suggest",
    "once",
    "once, answered",
    "once, inside",
    "once, equipment folded",
)
ONE_GROUP: Final = "one outside group"


@dataclass(frozen=True, slots=True)
class CountedRow:
    """A counted row of one run: its label's takeoff key, its photo group and side, the
    count it was priced on and its dollars."""

    id: uuid.UUID
    key: str
    group: str
    side: ci.Side | None
    count: int
    total: Decimal
    room_type: str | None = None

    @property
    def unit(self) -> Decimal:
        return self.total / self.count if self.count else Decimal(0)


def counted_rows(document: Mapping[str, Any], keys: frozenset[str]) -> list[CountedRow]:
    """The component rows of an export whose label is one of ``keys`` and that are priced on
    a count (unit EA with a quantity), in the export's order."""
    out: list[CountedRow] = []
    for asset in document.get("assets") or []:
        label = asset.get("label")
        if not isinstance(label, str) or asset.get("component_id") is None:
            continue
        key = takeoff_key(label)
        quantity = asset.get("quantity")
        if key not in keys or asset.get("unit") != "EA" or quantity in (None, "", 0, "0.00"):
            continue
        count = int(Decimal(str(quantity)))
        if count < 1:
            continue
        out.append(
            CountedRow(
                id=uuid.UUID(str(asset["id"])),
                key=key,
                group=str(asset.get("room_name") or ""),
                side=ci.side_of(asset.get("room_type")),
                count=count,
                total=Decimal(str(asset.get("total") or 0)),
                room_type=asset.get("room_type"),
            )
        )
    return out


def study_total(document: Mapping[str, Any]) -> Decimal:
    """The sum of every asset's cost total (the denominator of the dollar percentages)."""
    return sum(
        (Decimal(str(a.get("total") or 0)) for a in document.get("assets") or []), Decimal(0)
    )


@dataclass(frozen=True, slots=True)
class Priced:
    """One label of one run under one alternative."""

    units: int  # the count the label is priced at
    dollars: Decimal
    rows: int  # rows of the label
    lines: int  # rows still carrying a quantity
    suggestions: int  # rows suggested (one confirmation or refusal each)
    wrong: int  # rows folded or suggested onto a row that is another physical item


def _rule_rows(rows: Sequence[CountedRow]) -> list[ci.Row]:
    return [
        ci.Row(
            id=r.id,
            key=r.key,
            side=r.side,
            count=r.count,
            # A row with no room type recorded keeps what its side says.
            outdoors=ci.equipment_place(r.room_type, r.key) if r.room_type else None,
            no_side=r.room_type in ci.NO_SIDE_ROOMS,
        )
        for r in rows
    ]


def _inside_always(rows: Sequence[CountedRow]) -> ci.Counted:
    """The harness's variant: an opening with rows on both sides is counted from inside."""
    out = ci.Counted({}, {}, {})
    by_key: dict[str, list[CountedRow]] = {}
    for r in rows:
        if r.key in ci.OPENINGS and r.side is not None:
            by_key.setdefault(r.key, []).append(r)
    for key, group in by_key.items():
        inside = [r for r in group if r.side == "inside"]
        outside = [r for r in group if r.side == "outside"]
        if not inside or not outside:
            continue
        carrier = max(inside, key=lambda r: r.count)
        out.totals[carrier.id] = ci.Total(
            key=key,
            count=sum(r.count for r in inside),
            counted_on="inside",
            outside=sum(r.count for r in outside),
            inside=sum(r.count for r in inside),
            outside_rows=len(outside),
            inside_rows=len(inside),
        )
        for r in group:
            if r.id != carrier.id:
                out.followers[r.id] = ci.Membership(carrier.id, "basis", ci.RULE_OPENING)
    return out


def price(
    rows: Sequence[CountedRow], truth: Mapping[str, Any], alternative: str
) -> dict[str, Priced]:
    """Every label of one run under ``alternative``."""
    if alternative == "per group":
        made = ci.Counted({}, {}, {})
    elif alternative == "suggest":
        made = ci.plan(_rule_rows(rows), "suggest")
    elif alternative == "once, inside":
        made = _inside_always(rows)
    else:
        made = ci.plan(_rule_rows(rows), "once")
    by_id = {r.id: r for r in rows}
    followers = {rid: m.host for rid, m in made.followers.items()}
    suggested = dict(made.suggested)
    if alternative == "once, equipment folded":
        followers.update(
            {rid: host for rid, host in suggested.items() if by_id[rid].key in ci.EQUIPMENT}
        )
        suggested = {rid: host for rid, host in suggested.items() if rid not in followers}
    confirmed = dict(followers)
    if alternative == "suggest":
        confirmed.update(suggested)  # scored with every suggestion confirmed
    if alternative == "once, answered":
        confirmed.update(
            {
                rid: host
                for rid, host in suggested.items()
                if item_of(truth, by_id[rid].key, by_id[rid].group)
                == item_of(truth, by_id[host].key, by_id[host].group)
                and isinstance(
                    (truth.get("labels") or {}).get(by_id[rid].key, {}).get("items"), Mapping
                )
            }
        )
    out: dict[str, Priced] = {}
    for key in sorted({r.key for r in rows}):
        group = [r for r in rows if r.key == key]
        units, dollars, lines = 0, Decimal(0), 0
        for r in group:
            if r.id in confirmed:
                continue
            total = made.totals.get(r.id)
            n = r.count if total is None else total.carried
            units += n
            dollars += r.unit * n
            lines += 1
        named = {
            rid: host for rid, host in {**followers, **suggested}.items() if by_id[rid].key == key
        }
        wrong = 0
        if isinstance((truth.get("labels") or {}).get(key, {}).get("items"), Mapping):
            wrong = sum(
                item_of(truth, key, by_id[rid].group) != item_of(truth, key, by_id[host].group)
                for rid, host in named.items()
            )
        out[key] = Priced(
            units=units,
            dollars=dollars,
            rows=len(group),
            lines=lines,
            suggestions=sum(by_id[rid].key == key for rid in suggested),
            wrong=wrong,
        )
    return out


def over_under(units: int, entry: Mapping[str, Any]) -> float:
    """How far ``units`` is outside the truth's range, in percent of the bound it passed:
    positive over the top, negative under the bottom, 0 inside."""
    low, high = int(entry["low"]), int(entry["high"])
    if units > high:
        return round(100 * (units - high) / high, 1)
    if units < low:
        return round(-100 * (low - units) / low, 1)
    return 0.0


def _span(values: Sequence[float | int], suffix: str = "") -> str:
    lo, hi = min(values), max(values)

    def f(v: float | int) -> str:
        return f"{v:+g}" if suffix == "%" and v else f"{v:g}"

    return f"{f(lo)}{suffix}" if lo == hi else f"{f(lo)} to {f(hi)}{suffix}"


def one_group_sides(
    prediction: Mapping[str, Any], outside_rooms: frozenset[str], keys: frozenset[str]
) -> list[dict[str, dict[str, int]]]:
    """Per repeat of a stored room-inventory prediction (``{room: {"repeats": [{label:
    count}]}}``, or ``{room: {label: count}}`` for a single reading; the outside photographs
    one room): each label's count ``{"inside": n, "outside": m}``."""

    def readings(value: Any) -> list[Mapping[str, Any]]:
        if not isinstance(value, Mapping):
            return []
        repeats = value.get("repeats")
        return list(repeats) if isinstance(repeats, list) else [value]

    rooms = {room: readings(value) for room, value in prediction.items()}
    out: list[dict[str, dict[str, int]]] = []
    for i in range(max((len(r) for r in rooms.values()), default=0)):
        sides: dict[str, dict[str, int]] = {}
        for room, reps in rooms.items():
            if i >= len(reps):
                continue
            side = "outside" if room in outside_rooms else "inside"
            for label, count in reps[i].items():
                key = takeoff_key(str(label))
                if key in keys and isinstance(count, int) and not isinstance(count, bool):
                    sides.setdefault(key, {"inside": 0, "outside": 0})[side] += count
        out.append(sides)
    return out


def one_group(
    prediction: Mapping[str, Any], outside_rooms: frozenset[str], keys: frozenset[str]
) -> list[dict[str, int]]:
    """Per repeat of such a prediction: the units each label would be priced at with ``once``
    on top (an opening on its larger side, everything else summed)."""
    return [
        {
            key: max(s["inside"], s["outside"])
            if key in ci.OPENINGS
            else s["inside"] + s["outside"]
            for key, s in sides.items()
        }
        for sides in one_group_sides(prediction, outside_rooms, keys)
    ]


def table(
    runs: Mapping[str, Sequence[CountedRow]],
    totals: Mapping[str, Decimal],
    truth: Mapping[str, Any],
    grouped: Mapping[str, Sequence[Mapping[str, int]]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One line per label and alternative, and the study-level summary per alternative."""
    labels = truth.get("labels") or {}
    lines: list[dict[str, Any]] = []
    summary: dict[str, Any] = {}
    priced = {a: {name: price(rows, truth, a) for name, rows in runs.items()} for a in ALTERNATIVES}
    units_price: dict[str, list[Decimal]] = {}
    for rows in runs.values():
        for r in rows:
            units_price.setdefault(r.key, []).append(r.unit)
    mean_unit = {k: sum(v, Decimal(0)) / len(v) for k, v in units_price.items()}
    mean_total = sum(totals.values(), Decimal(0)) / len(totals) if totals else Decimal(0)
    for key in sorted(labels):
        entry = labels[key]
        for a in ALTERNATIVES:
            per_run = [p[key] for p in priced[a].values() if key in p]
            if not per_run:
                continue
            lines.append(
                {
                    "label": key,
                    "alternative": a,
                    "runs": len(per_run),
                    "rows": _span([p.rows for p in per_run]),
                    "lines": _span([p.lines for p in per_run]),
                    "units": _span([p.units for p in per_run]),
                    "truth": f"{entry['low']} to {entry['high']}"
                    if entry["low"] != entry["high"]
                    else str(entry["low"]),
                    "outside range": _span([over_under(p.units, entry) for p in per_run], "%"),
                    "against the count": _span(
                        [
                            round(100 * (p.units - entry["count"]) / entry["count"], 1)
                            for p in per_run
                        ],
                        "%",
                    ),
                    "suggestions": sum(p.suggestions for p in per_run),
                    "wrong": sum(p.wrong for p in per_run),
                }
            )
        for name, repeats in grouped.items():
            units = [rep.get(key, 0) for rep in repeats]
            if not units:
                continue
            lines.append(
                {
                    "label": key,
                    "alternative": f"{ONE_GROUP} ({name})",
                    "runs": len(units),
                    "rows": "",
                    "lines": "",
                    "units": _span(units),
                    "truth": f"{entry['low']} to {entry['high']}"
                    if entry["low"] != entry["high"]
                    else str(entry["low"]),
                    "outside range": _span([over_under(u, entry) for u in units], "%"),
                    "against the count": _span(
                        [round(100 * (u - entry["count"]) / entry["count"], 1) for u in units], "%"
                    ),
                    "suggestions": 0,
                    "wrong": 0,
                }
            )
    # Dollars priced beyond the truth's count, all labels, as a share of the study's total.
    for a in ALTERNATIVES:
        shares, rows_n, lines_n = [], [], []
        for name, per_label in priced[a].items():
            extra = Decimal(0)
            for key, p in per_label.items():
                if key not in labels or not p.units:
                    continue
                extra += p.dollars - (p.dollars / p.units) * int(labels[key]["count"])
            shares.append(round(float(100 * extra / totals[name]), 2) if totals[name] else 0.0)
            rows_n.append(sum(p.rows for k, p in per_label.items() if k in labels))
            lines_n.append(sum(p.lines for k, p in per_label.items() if k in labels))
        summary[a] = {
            "rows": _span(rows_n),
            "lines": _span(lines_n),
            "dollars beyond the count, % of the study": _span(shares, "%"),
            "suggestions": sum(
                p.suggestions for per in priced[a].values() for k, p in per.items() if k in labels
            ),
            "wrong": sum(
                p.wrong for per in priced[a].values() for k, p in per.items() if k in labels
            ),
        }
    for name, repeats in grouped.items():
        shares = []
        for rep in repeats:
            extra = sum(
                (
                    mean_unit.get(key, Decimal(0)) * (rep.get(key, 0) - int(labels[key]["count"]))
                    for key in labels
                ),
                Decimal(0),
            )
            shares.append(round(float(100 * extra / mean_total), 2) if mean_total else 0.0)
        summary[f"{ONE_GROUP} ({name})"] = {
            "rows": "",
            "lines": "",
            "dollars beyond the count, % of the study": _span(shares, "%"),
            "suggestions": 0,
            "wrong": 0,
        }
    return lines, summary


def per_run(
    runs: Mapping[str, Sequence[CountedRow]],
    totals: Mapping[str, Decimal],
    truth: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """One line per run: the rows of the truth's labels, the rows still carrying a quantity
    under ``once``, and the dollars priced beyond the truth's count as a percentage of the
    study's total, today and under ``once``."""
    labels = truth.get("labels") or {}
    out: list[dict[str, Any]] = []
    for name, rows in runs.items():
        line: dict[str, Any] = {"run": name}
        for a in ("per group", "once"):
            priced = {k: p for k, p in price(rows, truth, a).items() if k in labels}
            extra = sum(
                (
                    p.dollars - (p.dollars / p.units) * int(labels[k]["count"])
                    for k, p in priced.items()
                    if p.units
                ),
                Decimal(0),
            )
            line[f"rows, {a}"] = sum(p.lines for p in priced.values())
            line[f"units, {a}"] = sum(p.units for p in priced.values())
            line[f"beyond the count, {a}"] = (
                f"{round(float(100 * extra / totals[name]), 2):+g}%" if totals[name] else ""
            )
            line[f"suggested, {a}"] = sum(p.suggestions for p in priced.values())
        out.append(line)
    return out


def markdown_runs(lines: Sequence[Mapping[str, Any]]) -> str:
    if not lines:
        return ""
    head = list(lines[0])
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(line[h]) for h in head) + " |" for line in lines]
    return "\n".join(out)


def markdown(lines: Sequence[Mapping[str, Any]], summary: Mapping[str, Any]) -> str:
    head = [
        "label",
        "alternative",
        "runs",
        "rows",
        "lines",
        "units",
        "truth",
        "outside range",
        "against the count",
        "suggestions",
        "wrong",
    ]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(line[h]) for h in head) + " |" for line in lines]
    cols = ["rows", "lines", "dollars beyond the count, % of the study", "suggestions", "wrong"]
    out += ["", "| alternative | " + " | ".join(cols) + " |", "|" + "---|" * (len(cols) + 1)]
    out += [f"| {a} | " + " | ".join(str(s[c]) for c in cols) + " |" for a, s in summary.items()]
    return "\n".join(out)


def synthetic() -> tuple[dict[str, list[CountedRow]], dict[str, Decimal], dict[str, Any]]:
    """A made-up property in two runs: six windows (four seen inside, all six outside over
    two overlapping views), one garage door seen from both sides, one condenser seen from
    two groups, and two panels that are two panels."""

    def rows(spec: Sequence[tuple[str, str, str, int, int]]) -> list[CountedRow]:
        return [
            CountedRow(uuid.uuid4(), k, g, ci.side_of(t), n, Decimal(n * unit))
            for k, g, t, n, unit in spec
        ]

    base = [
        ("window", "Front", "exterior", 4, 500),
        ("window", "Side", "exterior", 4, 500),
        ("window", "Bed", "bedroom", 2, 500),
        ("window", "Kitchen", "kitchen", 2, 500),
        ("garage_door", "Front", "exterior", 1, 3000),
        ("garage_door", "Garage", "garage", 1, 3000),
        ("ac_condenser", "Side", "exterior", 1, 3000),
        ("ac_condenser", "Meter", "exterior", 1, 3000),
        ("electrical_panel", "Meter", "exterior", 1, 2000),
        ("electrical_panel", "Rear", "exterior", 1, 2000),
    ]
    runs = {"a": rows(base), "b": rows(base[:8])}
    totals = {"a": Decimal(100000), "b": Decimal(100000)}
    truth = {
        "version": 0,
        "labels": {
            "window": {"count": 6, "low": 6, "high": 6},
            "garage_door": {"count": 1, "low": 1, "high": 1, "items": {"door": ["*"]}},
            "ac_condenser": {"count": 1, "low": 1, "high": 1, "items": {"unit": ["*"]}},
            "electrical_panel": {
                "count": 2,
                "low": 2,
                "high": 2,
                "items": {"main": ["Meter"], "sub": ["*"]},
            },
        },
    }
    return runs, totals, truth


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.counted_items", description=__doc__)
    parser.add_argument("runs", nargs="*", help="NAME=PATH of an export or a rows file")
    parser.add_argument("--truth", type=Path)
    parser.add_argument(
        "--one-group",
        action="append",
        default=[],
        help="NAME=PATH of a stored room-inventory prediction",
    )
    parser.add_argument(
        "--outside-rooms",
        default="",
        help="comma-separated room ids of the prediction that are outside",
    )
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
    grouped: dict[str, list[dict[str, int]]] = {}
    grouped_sides: dict[str, list[dict[str, dict[str, int]]]] = {}
    if args.dry_run:
        runs, totals, truth = synthetic()
    else:
        if args.truth is None or not args.runs:
            print("give --truth and at least one NAME=PATH, or --dry-run", file=sys.stderr)
            return 2
        truth = json.loads(args.truth.read_text())
        if rec is not None:
            rec.dataset(args.truth)
        keys = frozenset(truth.get("labels") or {})
        runs, totals = {}, {}
        for spec in args.runs:
            name, _, path = spec.partition("=")
            document = json.loads(Path(path).read_text())
            if any(
                isinstance(a.get("takeoff_inputs"), Mapping)
                and (
                    a["takeoff_inputs"].get(ci.COUNTED_INPUT)
                    or a["takeoff_inputs"].get("same_item")
                )
                for a in document.get("assets") or []
            ):
                print(f"{name}: rows already share an item; not a before revision", file=sys.stderr)
                return 2
            if rec is not None:
                rec.input(name, Path(path))
            runs[name] = counted_rows(document, keys)
            totals[name] = study_total(document)
        outside = frozenset(r for r in args.outside_rooms.split(",") if r)
        for spec in args.one_group:
            name, _, path = spec.partition("=")
            if rec is not None:
                rec.input(f"one-group:{name}", Path(path))
            prediction = json.loads(Path(path).read_text())
            grouped[name] = one_group(prediction, outside, keys)
            grouped_sides[name] = one_group_sides(prediction, outside, keys)
    lines, summary = table(runs, totals, truth, grouped)
    print(markdown(lines, summary))
    by_run = per_run(runs, totals, truth)
    print("\n" + markdown_runs(by_run))
    if grouped_sides:
        print("\none outside group, the openings' two sides (outside / inside per reading):")
        for name, readings in grouped_sides.items():
            for key in sorted(ci.OPENINGS):
                cells = [f"{r[key]['outside']} / {r[key]['inside']}" for r in readings if key in r]
                if cells:
                    print(f"  {name} {key}: " + ", ".join(cells))
    if rec is not None:
        for key in sorted(truth.get("labels") or {}):
            rec.case(key, "passed", kind="label")
        rec.finish(
            {
                "runs": {n: len(r) for n, r in runs.items()},
                "labels": lines,
                "summary": summary,
                "per_run": by_run,
                "one_group_sides": grouped_sides,
            }
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
