"""``python -m evals.cost_materials``: what pricing by material changes, on stored exports.

What it measures (EVAL_REPORT 117). The cost table priced a component by its label alone, so
an asphalt driveway took the 4-inch concrete line. The table now lists the materials each
row's line is for and may carry a row per material (:mod:`basis.domain.cost_table`). Without a
paid run this answers three questions:

1. **The table** (``table``): per label, the materials its own row is for, the materials its
   other rows price, and each row's price as a ratio of the label's own row (ratios only; the
   prices are licensed and stay in the private file).
2. **The size of the problem** (``audit``): on each export, every itemized row is matched to
   the table by its label and the export's ``material`` (:meth:`CostTable.choose`): ``label``
   (the row is for any material), ``material`` (a row lists it), ``assumed`` (the material was
   not identified) or ``other`` (identified, and no row lists it), with the row count and the
   stored dollars on each, and for the rows whose material is not the one their label's own
   row is for, which pairs they are.
3. **Before and after** (``replay``): each export is repriced three ways with the same year
   and location factors (:func:`evals.reprice_export.reprice`: ``label``, the pricing before
   section 117; ``flag``; ``strict``, the production setting), the structure model is rebuilt
   on each (:func:`evals.structure_sweep.run_cell`, so a dollar taken off an itemized row
   inside the square-foot model goes to that component's concealed residual, as in the
   pipeline), and the final class shares, their error against the engineer's report and the
   reconciliation are reported side by side. Two regression checks ride along. ``label`` is
   checked against the stored export: a row whose recorded base price (``cost_trail.base``) is
   not its row's price in today's table is counted (``stored_base_differs``; the exports of
   before section 78 carry the six placeholder rows it removed), so a changed table cannot
   pass as a material effect. And every row whose table match is ``label`` (its label is
   priced whatever the material) or whose material is the one its label's own row is for
   must have the same total under ``flag`` and ``strict`` as under ``label``
   (``unchanged_rows_changed``, expected 0).

A row the engineer priced keeps the engineer's price in every setup. An export that has such
rows is replayed a second time as ``<name> (table prices)``, with those rows priced by the
table: where the engineer took the price from the book's line for the material, ``strict``
must arrive at the engineer's dollars and ``label`` must not. Under ``strict`` the rows whose
material has no row are unpriced: their count and stored dollars are what the report is
withheld for until the engineer prices them. ``newly_flagged`` counts the rows a setup sends
to review that the stored export did not.

Usage (from ``backEnd/``; nothing is paid)::

    python -m evals.cost_materials EXPORT/rev-1.json [more exports ...] \\
        --cost-table costs/unit_costs_rsmeans_2020.json [--supplement hci.json] \\
        [--labels-dir LABELS] --out RUN_DIR
    python -m evals.cost_materials --dry-run --out RUN_DIR   # a synthetic table and export

The run leaves the usual record (:mod:`evals.record`) and ``cost_materials.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Final

from basis.domain.cost_indices import supplement_for
from basis.domain.cost_table import CostRow, CostTable, load_cost_table, parse_cost_table
from basis.domain.costs import MATERIAL_PRICINGS, MaterialPricing
from evals import record
from evals.e2e_report import default_labels_path, load_report, load_rows
from evals.reprice_export import reprice
from evals.structure_replay import PRODUCTION, ReplayError
from evals.structure_sweep import BUCKETS, baseline_scores, run_cell
from evals.takeoff_constants import engineer_shares, priced_summary

COMPONENT: Final = "cost_materials"
VERSION: Final = "v1"
CENT: Final = Decimal("0.01")
MATCHES: Final = ("label", "material", "assumed", "other")


def _concealed(asset: Mapping[str, Any]) -> bool:
    inputs = asset.get("takeoff_inputs")
    return isinstance(inputs, dict) and bool(inputs.get("concealed"))


def _price(row: CostRow) -> Decimal:
    """The row's installed price per takeoff unit (Total Incl O&P; the bare total without)."""
    return row.total_incl_op if row.total_incl_op is not None else row.total


def _ratio(value: Decimal, base: Decimal) -> float | None:
    return None if not base else float((value / base).quantize(Decimal("0.01"), ROUND_HALF_UP))


def _pct(part: Decimal, whole: Decimal) -> float:
    return float((part / whole * 100).quantize(CENT, ROUND_HALF_UP)) if whole else 0.0


# --------------------------------------------------------------------------- 1. the table


def table_rows(table: CostTable, vocabulary: Sequence[str]) -> list[dict[str, Any]]:
    """One entry per label: its unit, the materials its own row is for and assumes, and its
    rows in other materials with each one's price as a ratio of the label's own row."""
    out = []
    for label in sorted(table.rows):
        own = table.rows[label]
        variants = table.variants.get(label, ())
        priced = set(table.priced_materials(label))
        out.append(
            {
                "label": label,
                "unit": own.unit,
                "materials": list(own.materials),
                "assumption": own.assumption,
                "source": own.source,
                "by_material": bool(own.materials),
                "variants": [
                    {
                        "key": v.key,
                        "materials": list(v.materials),
                        "assumption": v.assumption,
                        "source": v.source,
                        "ratio_to_label_row": _ratio(_price(v), _price(own)),
                    }
                    for v in variants
                ],
                # The vocabulary's materials no row of a by-material label lists: a
                # component of the label in one of them is not priced under ``strict``.
                "materials_without_a_row": sorted(m for m in vocabulary if m not in priced)
                if own.materials
                else [],
            }
        )
    return out


# --------------------------------------------------------------------------- 2. the audit


def audit(document: Mapping[str, Any], table: CostTable) -> dict[str, Any]:
    """The export's itemized rows by how the table matches their label and material, with the
    stored dollars on each (module doc, 2). ``off_assumption`` lists the pairs whose material
    is identified and is not one the label's own row is for (what the export priced on the
    wrong material's line), whether or not another row now prices them."""
    counts: Counter[str] = Counter()
    dollars: dict[str, Decimal] = dict.fromkeys(MATCHES, Decimal(0))
    pairs: dict[tuple[str, str, str], list[Any]] = {}
    itemized = priced = no_row = 0
    total = Decimal(0)
    for asset in document["assets"]:
        if _concealed(asset) or asset.get("bucket") == "land":
            continue
        itemized += 1
        amount = None if asset.get("total") is None else Decimal(str(asset["total"]))
        if amount is not None:
            priced += 1
            total += amount
        choice = table.choose(str(asset["label"]), asset.get("material"))
        if choice is None:
            no_row += 1
            continue
        counts[choice.match] += 1
        dollars[choice.match] += amount or Decimal(0)
        own = table.rows[str(asset["label"])]
        if choice.material is not None and own.materials and choice.material not in own.materials:
            key = (str(asset["label"]), choice.material, choice.match)
            entry = pairs.setdefault(key, [0, Decimal(0)])
            entry[0] += 1
            entry[1] += amount or Decimal(0)
    return {
        "itemized": itemized,
        "priced": priced,
        "priced_total": str(total.quantize(CENT)),
        "no_row_for_label": no_row,
        "by_match": {
            m: {
                "rows": counts[m],
                "share_of_priced_dollars_pct": _pct(dollars[m], total),
            }
            for m in MATCHES
        },
        "off_assumption": [
            {
                "label": label,
                "material": material,
                "now": "a row for the material" if match == "material" else "no row",
                "rows": rows,
                "share_of_priced_dollars_pct": _pct(amount, total),
            }
            for (label, material, match), (rows, amount) in sorted(
                pairs.items(), key=lambda kv: (-kv[1][1], kv[0])
            )
        ],
        "off_assumption_rows": sum(v[0] for v in pairs.values()),
        "off_assumption_share_pct": _pct(sum((v[1] for v in pairs.values()), Decimal(0)), total),
    }


# --------------------------------------------------------------------------- 3. the replay


def replay_setup(
    name: str,
    document: dict[str, Any],
    materials: MaterialPricing,
    *,
    table: CostTable,
    supplement: Any,
    rows: Any,
    report: Any,
    baseline: tuple[int, int] | None,
    keep_engineer_prices: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """One export under one material setup, as ``(result, the repriced export)``: the reprice
    counts, the itemized rows' class shares, and (when the engineer's labels are given) the
    final shares after the structure model, their error against the engineer's and the
    reconciliation."""
    repriced, changes = reprice(
        document,
        cost_table=table,
        state=None,
        zip_code=None,
        supplement=supplement,
        cost_basis="installed",
        overhead="pro_rata",
        materials=materials,
        keep_engineer_prices=keep_engineer_prices,
    )
    counts = changes["counts"]
    summary = priced_summary(repriced["assets"])
    flagged_before = {a.get("id") for a in document["assets"] if a.get("needs_review")}
    out: dict[str, Any] = {
        "export": name,
        "materials": materials,
        "priced": summary["priced"],
        "priced_total": summary["total"],
        "itemized_shares_pct": summary["shares"],
        "by_match": {m: counts.get(f"material_{m}", 0) for m in MATCHES},
        "material_not_priced": counts.get("material_not_priced", 0),
        "engineer_priced": counts.get("engineer_priced", 0),
        "not_repriced": counts.get("not_repriced", 0),
        "newly_flagged": sum(
            1
            for a in repriced["assets"]
            if a.get("needs_review") and a.get("id") not in flagged_before and not _concealed(a)
        ),
        "final_shares_pct": None,
        "final_share_error_pct": None,
        "mean_class_error_pct": None,
        "status": None,
        "gap_pct": None,
    }
    if rows is not None and report is not None and baseline is not None:
        cell = run_cell(
            name,
            repriced,
            PRODUCTION,
            cost_table=table,
            rows=rows,
            report=report,
            baseline=baseline,
            supplement=supplement,
            label=materials,
        )
        if cell.sourced:
            out.update(
                final_shares_pct=cell.bucket_share_pct,
                final_share_error_pct=cell.bucket_error_pct,
                mean_class_error_pct=cell.mean_bucket_error_pct,
                status=cell.status,
                gap_pct=cell.gap_share_pct,
            )
    return out, repriced


def stored_base_differs(document: Mapping[str, Any], table: CostTable) -> int | None:
    """The itemized rows whose recorded base price (``cost_trail.base``, a ``unit_price``
    trail) is not their row's price in ``table`` on the recorded basis; None when the export
    records no trail."""
    seen = differs = 0
    for asset in document["assets"]:
        trail = asset.get("cost_trail")
        if _concealed(asset) or not isinstance(trail, dict) or trail.get("kind") != "unit_price":
            continue
        base = trail.get("base") or {}
        seen += 1
        row = table.rows.get(str(base.get("row")))
        if row is None:
            differs += 1
            continue
        installed = base.get("basis") == "installed" and row.total_incl_op is not None
        price = row.total_incl_op if installed else row.total
        differs += Decimal(str(base.get("unit_cost"))) != price
    return differs if seen else None


def unchanged_rows_changed(
    before: Mapping[str, Any], after: Mapping[str, Any], table: CostTable
) -> int:
    """The rows material pricing must not touch (their label is priced whatever the material,
    or their material is the one their label's own row is for) whose total under ``after``
    differs from ``before`` (the ``label`` setup of the same export). Expected 0."""
    totals = {a.get("id"): a.get("total") for a in before["assets"]}
    changed = 0
    for asset in after["assets"]:
        choice = table.choose(str(asset["label"]), asset.get("material"))
        if choice is None or _concealed(asset):
            continue
        own = table.rows[str(asset["label"])]
        if choice.match == "label" or (choice.match == "material" and choice.row is own):
            changed += totals.get(asset.get("id")) != asset.get("total")
    return changed


def withheld(document: Mapping[str, Any], table: CostTable) -> dict[str, Any]:
    """What ``strict`` leaves unpriced on the export as stored: the rows and their stored
    dollars (a row the engineer priced is not one of them)."""
    rows = 0
    amount = total = Decimal(0)
    for asset in document["assets"]:
        if _concealed(asset) or asset.get("bucket") == "land" or asset.get("total") is None:
            continue
        total += Decimal(str(asset["total"]))
        trail = asset.get("cost_trail")
        if isinstance(trail, dict) and trail.get("kind") == "engineer_price":
            continue
        choice = table.choose(str(asset["label"]), asset.get("material"))
        if choice is not None and choice.match == "other":
            rows += 1
            amount += Decimal(str(asset["total"]))
    return {"rows": rows, "share_of_priced_dollars_pct": _pct(amount, total)}


# --------------------------------------------------------------------------- the dry run

DRY_TABLE: Final[dict[str, Any]] = {
    "schema_version": 1,
    "name": "dry_run",
    "base_year": 2020,
    "rows": {
        "driveway": {
            "unit": "SF",
            "material": 2,
            "labor": 1,
            "total_incl_op": 4,
            "source": "synthetic line 1",
            "assumption": "4-inch concrete",
            "materials": ["concrete"],
            "variants": [
                {
                    "unit": "SF",
                    "material": 0.5,
                    "labor": 0.25,
                    "total_incl_op": 1,
                    "source": "synthetic line 2",
                    "materials": ["asphalt"],
                }
            ],
        },
        "window": {"unit": "EA", "material": 200, "labor": 30, "source": "synthetic line 3"},
    },
}


def dry_document() -> dict[str, Any]:
    """A four-row export: an asphalt driveway, a brick one, one of no known material, and a
    window (a label the table prices whatever it is made of)."""

    def asset(
        label: str, material: str | None, quantity: str, unit: str, price: str
    ) -> dict[str, Any]:
        total = (Decimal(quantity) * Decimal(price)).quantize(CENT)
        return {
            "label": label,
            "material": material,
            "bucket": "y15" if label == "driveway" else "y27_5",
            "quantity": quantity,
            "unit": unit,
            "unit_cost": price,
            "total": str(total),
            "cost_source": "dry_run x1.0000 for 2020",
            "takeoff_inputs": {},
            "review_reason": None,
            "needs_review": False,
        }

    return {
        "format": "basis-export/2",
        "assets": [
            asset("driveway", "asphalt", "1000", "SF", "3.00"),
            asset("driveway", "brick", "500", "SF", "3.00"),
            asset("driveway", None, "200", "SF", "3.00"),
            asset("window", "wood", "10", "EA", "230.00"),
        ],
        "summary": {
            "takeoff": {
                "cost_year": 2020,
                "location_factor": "1.000",
                "location_source": "state CA (intake)",
            }
        },
    }


# --------------------------------------------------------------------------- the run


def vocabulary() -> list[str]:
    """The component vocabulary's materials that name a material."""
    from basis.domain.cost_table import UNIDENTIFIED
    from basis.vision.schemas import Material

    return [m.value for m in Material if m.value not in UNIDENTIFIED]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("exports", type=Path, nargs="*", help="rev-<n>.json files")
    parser.add_argument("--cost-table", type=Path, default=None)
    parser.add_argument("--supplement", type=Path, default=None)
    parser.add_argument("--labels-dir", type=Path, default=None)
    parser.add_argument("--no-structure", action="store_true", help="itemized shares only")
    parser.add_argument("--dry-run", action="store_true", help="a synthetic table and export")
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args(argv)


def export_name(path: Path) -> str:
    """``live_..._run4`` for ``.../live_..._run4/export/rev-1.json``; else the study folder's
    first eight characters with the revision (``b20e2f51 rev-9``)."""
    if path.parent.name == "export":
        return path.parent.parent.name
    if path.parent.name == "exports":
        return f"{path.parent.parent.name[:8]} {path.stem}"
    return path.stem


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    run = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    try:
        rows = report = None
        supplement = None
        if args.dry_run:
            table = parse_cost_table(DRY_TABLE)
            documents = [("dry_run", dry_document())]
        else:
            if args.cost_table is None or not args.exports:
                raise ValueError("give the exports and --cost-table (or --dry-run)")
            table = load_cost_table(str(args.cost_table))
            run.input("cost_table", args.cost_table)
            supplement = supplement_for(None if args.supplement is None else str(args.supplement))
            documents = []
            for path in args.exports:
                run.input(export_name(path), path)
                documents.append((export_name(path), json.loads(path.read_text("utf-8"))))
            if not args.no_structure:
                rows_path = default_labels_path("e2e_rows_v1.json", args.labels_dir)
                report_path = default_labels_path("engineer_report_v1.json", args.labels_dir)
                rows, report = load_rows(rows_path), load_report(report_path)
                run.dataset(rows_path)
                run.dataset(report_path)
        audits, replays, held = {}, [], {}
        for name, document in documents:
            audits[name] = audit(document, table)
            audits[name]["stored_base_differs"] = stored_base_differs(document, table)
            held[name] = withheld(document, table)
            baseline = (
                None
                if rows is None or report is None
                else baseline_scores(document, name, rows, report)
            )
            engineer_rows = sum(
                1
                for a in document["assets"]
                if isinstance(a.get("cost_trail"), dict)
                and a["cost_trail"].get("kind") == "engineer_price"
            )
            # An export with engineer-priced rows is also replayed with the table pricing them.
            for keep in (True, False) if engineer_rows else (True,):
                shown = name if keep else f"{name} (table prices)"
                by_label: dict[str, Any] | None = None
                for materials in MATERIAL_PRICINGS:
                    result, repriced = replay_setup(
                        shown,
                        document,
                        materials,
                        table=table,
                        supplement=supplement,
                        rows=rows,
                        report=report,
                        baseline=baseline,
                        keep_engineer_prices=keep,
                    )
                    if by_label is None:
                        by_label = repriced
                    result["unchanged_rows_changed"] = unchanged_rows_changed(
                        by_label, repriced, table
                    )
                    replays.append(result)
                    run.case(
                        f"{shown}:{materials}",
                        "passed" if result["unchanged_rows_changed"] == 0 else "failed",
                        detail={
                            "priced": result["priced"],
                            "material_not_priced": result["material_not_priced"],
                            "unchanged_rows_changed": result["unchanged_rows_changed"],
                        },
                    )
        tabled = table_rows(table, vocabulary())
        payload = {
            "table": tabled,
            "audit": audits,
            "withheld_by_strict": held,
            "replay": replays,
            "engineer_shares_pct": None if report is None else engineer_shares(report),
            "buckets": list(BUCKETS),
        }
        (args.out / "cost_materials.json").write_text(
            json.dumps(payload, indent=1, default=str) + "\n", encoding="utf-8"
        )
        by_material = [r for r in tabled if r["by_material"]]
        print(
            f"table: {len(table.rows)} labels, {len(by_material)} priced by material, "
            f"{sum(len(r['variants']) for r in by_material)} rows in other materials"
        )
        for name, found in audits.items():
            m = found["by_match"]
            print(
                f"{name:30s} itemized {found['itemized']:3d} off the row's material "
                f"{found['off_assumption_rows']:3d} ({found['off_assumption_share_pct']} % of $) "
                f"material {m['material']['rows']} assumed {m['assumed']['rows']} "
                f"other {m['other']['rows']}"
            )
        for r in replays:
            print(
                f"{r['export']:30s} {r['materials']:6s} priced {r['priced']:3d} "
                f"not priced {r['material_not_priced']:2d} new flags {r['newly_flagged']:2d} "
                f"itemized {r['itemized_shares_pct']} "
                f"final {r['final_shares_pct']} err {r['mean_class_error_pct']} {r['status']}"
            )
        run.finish(
            {
                "exports": len(documents),
                "setups": list(MATERIAL_PRICINGS),
                "labels": len(table.rows),
                "labels_by_material": len(by_material),
                "cost_usd": 0,
            }
        )
    except (ReplayError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        run.finish(None, status=record.STATUS_FAILED, exit_code=2, error=str(exc))
        return 2
    return 0


__all__ = [
    "audit",
    "dry_document",
    "export_name",
    "main",
    "replay_setup",
    "stored_base_differs",
    "table_rows",
    "unchanged_rows_changed",
    "withheld",
]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
