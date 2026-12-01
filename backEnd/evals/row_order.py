"""Two exports of one study, row by row: what differs apart from the ids (EVAL_REPORT 118).

Two revisions with the same content should export the same rows in the same order and print
the same report. This harness pairs each asset of export B with the asset of export A it is
the same row as, replaces every id by its partner's, and counts what is still different: rows,
quantities and prices, the row that carries a quantity measured once, the allocation and its
cents, positions in the export's lists, and the lines of the report built from each
(:func:`basis.report.model.build_report`). Nothing is paid and nothing is written but the run
record (``$BASIS_EVAL_DATA_DIR/verification/row_order/v1/``).

Rows are paired by the lineage ``process_assets`` records on each takeoff
(``takeoff_inputs.lineage``, :mod:`basis.domain.row_order`) when both exports carry it. An
export written before it was recorded carries none: its copies made by a reopen at the assets
review name the asset each copies (``takeoff_inputs.ordered_as``) and pair by that; otherwise
give ``--pairs``, a JSON object ``{component id in B: component id in A}`` read from the
study's ``carried_from`` chain (concealed rows, which have no component, pair by their label).

    python -m evals.row_order A.json B.json [--pairs pairs.json] --out DIR
    python -m evals.row_order --dry-run --out DIR      # two synthetic exports, for CI
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from basis.domain.row_order import LINEAGE, ORDERED_AS, lineage_of, ordered_as
from basis.report.model import ReportError, StudyReport, build_report
from evals.record import EvalRun

COMPONENT: Final = "row_order"
VERSION: Final = "v1"
UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# What a row is, whatever its ids.
FIELDS: Final = (
    "label",
    "material",
    "attachment",
    "room_name",
    "room_type",
    "room_floor",
    "category",
    "bucket",
    "recovery_period",
    "irs_section",
    "method",
    "needs_review",
    "review_reason",
    "quantity",
    "unit",
    "formula",
    "unit_cost",
    "total",
    "cost_year",
    "location_factor",
    "cost_source",
    "cost_trail",
)
PRICED: Final = ("quantity", "unit", "unit_cost", "total")
ALLOCATED: Final = ("bucket", "rcn", "rcnld", "allocated", "rounding_cents")
MEASURED_WITH: Final = "measured_with_asset"
PRINTED: Final = (
    "description",
    "location",
    "quantity",
    "masterformat",
    "rcn",
    "allocated",
    "bucket",
    "asset_class",
    "also_in",
)


def pair(
    a: Mapping[str, Any], b: Mapping[str, Any], pairs: Mapping[str, str] | None = None
) -> dict[str, str]:
    """``{asset id in b: asset id in a}`` for the rows that are the same row."""
    lineage_a = {
        lin: str(x["id"]) for x in a["assets"] if (lin := lineage_of(x.get("takeoff_inputs")))
    }
    # A copy of a row with no lineage names the asset it copies (``ordered_as``): A's own
    # asset, or the one A's row is itself a copy of.
    copied_a = {
        ordered_as(x.get("takeoff_inputs"), str(x["id"])): str(x["id"]) for x in a["assets"]
    }
    by_component = {str(x["component_id"]): str(x["id"]) for x in a["assets"] if x["component_id"]}
    by_label = {x.get("label"): str(x["id"]) for x in a["assets"] if not x["component_id"]}
    out: dict[str, str] = {}
    for row in b["assets"]:
        lineage = lineage_of(row.get("takeoff_inputs"))
        copy_of = (row.get("takeoff_inputs") or {}).get(ORDERED_AS)
        if lineage is not None and lineage in lineage_a:
            found: str | None = lineage_a[lineage]
        elif copy_of in copied_a:
            found = copied_a[copy_of]
        elif row["component_id"]:
            found = by_component.get((pairs or {}).get(str(row["component_id"]), ""))
        else:
            found = by_label.get(row.get("label"))
        if found is not None:
            out[str(row["id"])] = found
    return out


def _same(value_a: Any, value_b: Any, partner: Mapping[str, str], ids_b: frozenset[str]) -> bool:
    """Whether two values are equal once every id is read as the row it names: an asset id of
    A as its partner in B, any other id (a component, a room, a correction) as an id."""

    def text(value: Any, side: str) -> str:
        def swap(match: re.Match[str]) -> str:
            found = match.group(0)
            if side == "a" and found in partner:
                return "asset:" + partner[found]
            if side == "b" and found in ids_b:
                return "asset:" + found
            return "<id>"

        return UUID.sub(swap, json.dumps(value, sort_keys=True, default=str))

    return text(value_a, "a") == text(value_b, "b")


def _unmarked(value: Any) -> Any:
    """``value`` without the lineage key at any depth (a cost trail keeps the takeoff's
    inputs): a row built before the lineage was recorded is the same row with it."""
    if isinstance(value, Mapping):
        return {k: _unmarked(v) for k, v in value.items() if k not in (LINEAGE, ORDERED_AS)}
    if isinstance(value, list):
        return [_unmarked(v) for v in value]
    return value


def _lines(report: StudyReport, names: Mapping[str, str]) -> list[tuple[Any, ...]]:
    return [
        (*(getattr(i, f) for f in PRINTED), tuple(names.get(x, x) for x in i.asset_ids))
        for i in report.items
    ]


def _report(document: Mapping[str, Any]) -> StudyReport | None:
    try:
        return build_report(document)
    except ReportError:
        return None


def compare(
    a: Mapping[str, Any], b: Mapping[str, Any], pairs: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """The counts (module doc). ``report_lines_differing`` is None when either export has no
    report (its allocation was withheld)."""
    to_a = pair(a, b, pairs)
    partner = {old: new for new, old in to_a.items()}  # A asset id -> B asset id
    ids_b = frozenset(str(x["id"]) for x in b["assets"])
    rows_a = {str(x["id"]): x for x in a["assets"]}

    def same(one: Any, two: Any) -> bool:
        return _same(one, two, partner, ids_b)

    any_field = priced = carrying = 0
    for row in b["assets"]:
        was = rows_a.get(to_a.get(str(row["id"]), ""))
        if was is None:
            continue
        inputs_a = _unmarked(was.get("takeoff_inputs") or {})
        inputs_b = _unmarked(row.get("takeoff_inputs") or {})
        differs = [f for f in FIELDS if not same(_unmarked(was.get(f)), _unmarked(row.get(f)))]
        if differs or not same(inputs_a, inputs_b):
            any_field += 1
        priced += any(f in differs for f in PRICED)
        carrying += not same(inputs_a.get(MEASURED_WITH), inputs_b.get(MEASURED_WITH))

    def allocation(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        found = ((document.get("summary") or {}).get("basis") or {}).get("allocation") or {}
        return list(found.get("assets") or [])

    alloc_a = {str(x["asset_id"]): x for x in allocation(a)}
    alloc_b = {str(x["asset_id"]): x for x in allocation(b)}
    allocated = sum(
        1
        for new, old in to_a.items()
        if [alloc_a.get(old, {}).get(f) for f in ALLOCATED]
        != [alloc_b.get(new, {}).get(f) for f in ALLOCATED]
    )

    def positions(list_a: Sequence[str], list_b: Sequence[str]) -> int:
        """Places of B's list that hold another row than the same place of A's."""
        moved = [partner.get(x) for x in list_a]
        return sum(x != y for x, y in zip(moved, list_b, strict=False)) + abs(
            len(list_a) - len(list_b)
        )

    report_a, report_b = _report(a), _report(b)
    lines: int | None = None
    totals: bool | None = None
    if report_a is not None and report_b is not None:
        printed_a, printed_b = _lines(report_a, partner), _lines(report_b, {})
        lines = sum(x != y for x, y in zip(printed_a, printed_b, strict=False)) + abs(
            len(printed_a) - len(printed_b)
        )
        totals = report_a.depreciable_basis == report_b.depreciable_basis and [
            (c.bucket, c.allocated, c.items) for c in report_a.classes
        ] == [(c.bucket, c.allocated, c.items) for c in report_b.classes]
    return {
        "revision_a": a.get("revision"),
        "revision_b": b.get("revision"),
        "assets_a": len(a["assets"]),
        "assets_b": len(b["assets"]),
        "paired": len(to_a),
        "paired_by": "lineage"
        if all(lineage_of(x.get("takeoff_inputs")) for x in (*a["assets"], *b["assets"]))
        else "the asset each row copies"
        if all((x.get("takeoff_inputs") or {}).get(ORDERED_AS) for x in b["assets"])
        else "pairs file",
        "rows_differing": any_field,
        "rows_quantity_or_price": priced,
        "rows_carrying_row": carrying,
        "rows_allocation": allocated,
        "positions_assets": positions(
            [str(x["id"]) for x in a["assets"]], [str(x["id"]) for x in b["assets"]]
        ),
        "positions_allocation": positions(
            [str(x["asset_id"]) for x in allocation(a)], [str(x["asset_id"]) for x in allocation(b)]
        ),
        "report_lines_a": None if report_a is None else len(report_a.items),
        "report_lines_b": None if report_b is None else len(report_b.items),
        "report_lines_differing": lines,
        "totals_equal": totals,
    }


def same_content(result: Mapping[str, Any]) -> bool:
    """Every row paired and nothing different but the ids."""
    counts = (
        "rows_differing",
        "rows_quantity_or_price",
        "rows_carrying_row",
        "rows_allocation",
        "positions_assets",
        "positions_allocation",
    )
    return (
        result["paired"] == result["assets_a"] == result["assets_b"]
        and not any(result[c] for c in counts)
        and not result["report_lines_differing"]
    )


def synthetic(*, carrier: int = 0, ids: str = "a") -> dict[str, Any]:
    """A three-row export with no allocation: two roofs sharing one quantity (row ``carrier``
    carries it) and a window, under ids that start with ``ids``."""

    def uid(n: int) -> str:
        return f"{ord(ids):08x}-0000-4000-8000-{n:012x}"

    assets = []
    for n, label in enumerate(("roof", "roof", "window")):
        shared = label == "roof" and n != carrier
        assets.append(
            {
                "id": uid(n),
                "component_id": uid(10 + n),
                "label": label,
                "material": "metal",
                "room_name": f"Room {n}",
                "category": label,
                "bucket": "y27_5",
                "quantity": "0" if shared else "100",
                "unit": "SF",
                "total": "0.00" if shared else "500.00",
                "formula": f"see asset {uid(carrier)}" if shared else "area",
                "takeoff_inputs": {
                    LINEAGE: f"00000000-0000-4000-8000-{n:012x}",
                    **({MEASURED_WITH: uid(carrier)} if shared else {}),
                },
            }
        )
    return {"format": "basis-export/2", "revision": 1, "assets": assets, "summary": {}}


def render(result: Mapping[str, Any]) -> str:
    return "\n".join(f"{key}: {value}" for key, value in result.items())


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m evals.row_order", description=__doc__)
    parser.add_argument("exports", type=Path, nargs="*", help="A.json B.json (two exports)")
    parser.add_argument("--pairs", type=Path, default=None, help="{B component: A component}")
    parser.add_argument("--dry-run", action="store_true", help="two synthetic exports")
    parser.add_argument("--out", type=Path, required=True, help="the run directory")
    args = parser.parse_args(argv)
    if not args.dry_run and len(args.exports) != 2:
        parser.error("give two exports, or --dry-run")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run = EvalRun.begin(args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION)
    if args.dry_run:
        cases = {
            "the same rows under other ids": (synthetic(), synthetic(ids="b"), True),
            "another row carries the roof": (synthetic(), synthetic(carrier=1, ids="b"), False),
        }
        results = {}
        for name, (one, two, expected) in cases.items():
            results[name] = compare(one, two)
            ok = same_content(results[name]) is expected
            run.case(name, "passed" if ok else "failed", kind="pair")
        print(json.dumps(results, indent=1))
        run.finish({"dry_run": True, "results": results})
        return 0 if all(c["outcome"] == "passed" for c in run.cases) else 1
    path_a, path_b = args.exports
    run.input("export_a", path_a)
    run.input("export_b", path_b)
    pairs = None
    if args.pairs is not None:
        run.input("pairs", args.pairs)
        pairs = json.loads(args.pairs.read_text(encoding="utf-8"))
    result = compare(
        json.loads(path_a.read_text(encoding="utf-8")),
        json.loads(path_b.read_text(encoding="utf-8")),
        pairs,
    )
    name = f"revision {result['revision_a']} -> {result['revision_b']}"
    run.case(name, "passed" if same_content(result) else "failed", kind="pair")
    print(render(result))
    run.finish({"result": result, "same_content": same_content(result)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
