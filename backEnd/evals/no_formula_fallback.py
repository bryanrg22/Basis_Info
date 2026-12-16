"""``python -m evals.no_formula_fallback``: which rows the no-formula rule changes on stored
data (EVAL_REPORT 169, ``MEASURE_FORMULA_FALLBACK``).

**Stored exports** (``--exports``): each export's roof, siding, gutter and landscaping rows, in
the export's order, through the takeoff's own code (:class:`basis.activities.process_assets.
TakeoffPlan` built from the export's extraction fields and rooms, then ``_takeoff`` row by row,
once per setting). A row the export recorded on a measurement (a lidar draft, the engineer's
quantity) is reported as kept: the rule leaves such a row alone and a draft cannot be rebuilt
from an export (the shell is in the gather, not in the export). A row the export recorded on a
formula (``appraisal_derived``) is replayed: with the setting on (the old behaviour) the code
must give the formula again, with it off the row must wait for the engineer (the carrying row,
``input:<code>``) or be measured with the one that waits (quantity 0). The dollars the waiting
rows carried in the export are summed, against the export's priced total.

**The coverage houses** (``--coverage``, EVAL_REPORT 159's run): each stored gather's shell is
drafted by :func:`basis.domain.measure_drafts.exterior_drafts` under today's default settings;
a label it does not draft is a row that fell back on the formula and now waits.

Deterministic, no model call, no database, $0. Client figures go only to ``--out`` (under
``$BASIS_EVAL_DATA_DIR``); the EVAL_REPORT section quotes counts and shares.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from basis.activities.draft_inputs import shell_source
from basis.activities.process_assets import TakeoffPlan, _takeoff
from basis.config import Settings
from basis.db.models import Component, Room
from basis.domain import measure_drafts as md
from basis.domain import unmeasured
from basis.domain.measurements import measurements_from_fields
from basis.domain.money_inputs import MISSING_INPUT
from basis.domain.takeoffs import takeoff_key
from evals import record
from evals.structure_replay import field_rows

COMPONENT: Final = "no_formula_fallback"
VERSION: Final = "v1"
MEASURED_SOURCES: Final = frozenset({"draft", "engineer"})


def settings(fallback: bool) -> Settings:
    return Settings(_env_file=None, basis_env="test", measure_formula_fallback=fallback)


def _dec(value: Any) -> Decimal:
    try:
        return Decimal(str(value)) if value is not None else Decimal(0)
    except ArithmeticError:
        return Decimal(0)


def _uuid(value: Any) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return uuid.uuid5(uuid.NAMESPACE_URL, str(value))


def replay_export(document: Mapping[str, Any]) -> dict[str, Any]:
    """The export's outside rows under both settings (module doc)."""
    study = _uuid(document.get("study_id"))
    rooms = {
        _uuid(r["id"]): Room(
            id=_uuid(r["id"]),
            study_id=study,
            room_type=str(r.get("room_type") or ""),
            floor=r.get("floor"),
            name=r.get("name"),
        )
        for r in document.get("rooms") or []
    }
    read = measurements_from_fields(field_rows(document))
    measurements = None if read.is_empty else read
    plans = {
        name: TakeoffPlan.build(settings(fallback), measurements, list(rooms.values()))
        for name, fallback in (("formulas", True), ("no_formula", False))
    }
    measured: dict[str, dict[tuple[str, str], uuid.UUID]] = {name: {} for name in plans}
    priced_total = sum((_dec(a.get("total")) for a in document.get("assets") or []), Decimal(0))
    rows: list[dict[str, Any]] = []
    for asset in document.get("assets") or []:
        inputs = asset.get("takeoff_inputs") or {}
        key = takeoff_key(str(inputs.get("component") or asset.get("label") or ""))
        if key not in unmeasured.CODES or inputs.get("concealed"):
            continue
        recorded = str(inputs.get("quantity_source") or "")
        if inputs.get(MISSING_INPUT):
            recorded = f"missing:{inputs[MISSING_INPUT]}"
        room_id = asset.get("room_id")
        room = rooms.get(_uuid(room_id)) if room_id else None
        component = Component(
            id=_uuid(asset.get("component_id") or asset["id"]),
            study_id=study,
            room_id=None if room is None else room.id,
            label=key,
            raw={"count": int(inputs.get("count") or 1)},
        )
        row: dict[str, Any] = {
            "asset": str(asset["id"]),
            "label": key,
            "recorded_source": recorded,
            "recorded_with_row": bool(inputs.get("measured_with_asset")),
            "recorded_quantity": str(asset.get("quantity")),
            "recorded_total": str(_dec(asset.get("total"))),
        }
        for name, plan in plans.items():
            t = _takeoff(component, room, key, plan, measured[name], _uuid(asset["id"]))
            row[name] = {
                "quantity": f"{t.quantity} {t.unit}",
                "missing_input": t.inputs.get(MISSING_INPUT),
                "with_row": "measured_with_asset" in t.inputs,
                "quantity_source": t.inputs.get("quantity_source"),
            }
        if recorded in MEASURED_SOURCES:
            row["outcome"] = "kept: a measurement (the rule leaves it alone)"
        elif row["no_formula"]["missing_input"] == unmeasured.CODES[key]:
            row["outcome"] = "waits for the engineer (was a formula)"
        elif row["no_formula"]["with_row"]:
            row["outcome"] = "measured with the waiting row, $0 (was $0 on the formula row)"
        else:
            row["outcome"] = "other"
        rows.append(row)
    waiting = [r for r in rows if r["outcome"].startswith("waits")]
    # The dollars that stood on a formula: every formula row's recorded total (the export's own
    # carrying row holds them; the rows measured with it are $0). The replay's order is the
    # export's, not the order the rows were built in, so its waiting row may be another one.
    moved = sum(
        (_dec(r["recorded_total"]) for r in rows if r["recorded_source"] == "appraisal_derived"),
        Decimal(0),
    )
    # Each label's quantity for the property (the sum of its rows: one carries it, the others
    # are 0), as the export recorded it and as each setting writes it. With the formulas on, a
    # label the export priced on a formula must come back to the same quantity.
    totals: dict[str, dict[str, Decimal]] = {}
    for r in rows:
        total = totals.setdefault(r["label"], {"recorded": Decimal(0), "formulas": Decimal(0)})
        total["recorded"] += _dec(r["recorded_quantity"])
        total["formulas"] += _dec(r["formulas"]["quantity"].split()[0])
    formula_labels = {r["label"] for r in rows if r["recorded_source"] == "appraisal_derived"}
    return {
        "study_id": str(document.get("study_id")),
        "formula_labels_same_quantity_with_setting_on": sorted(
            label
            for label in formula_labels
            if totals[label]["recorded"] == totals[label]["formulas"]
        ),
        "formula_labels_other_quantity_with_setting_on": sorted(
            label
            for label in formula_labels
            if totals[label]["recorded"] != totals[label]["formulas"]
        ),
        "revision": document.get("revision"),
        "assets": len(document.get("assets") or []),
        "outside_rows": len(rows),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "waiting_by_label": dict(Counter(r["label"] for r in waiting)),
        "formula_rows_replayed_with_setting_on": sum(
            1
            for r in rows
            if r["recorded_source"] == "appraisal_derived"
            and r["formulas"]["quantity_source"] == "appraisal_derived"
        ),
        "dollars_waiting": str(moved),
        "priced_total": str(priced_total),
        "share_waiting_pct": (
            None if priced_total == 0 else float(round(moved / priced_total * 100, 2))
        ),
        "rows": rows,
    }


def coverage_houses(run_dir: Path) -> dict[str, Any]:
    """The coverage run's stored shells drafted under today's defaults (module doc)."""
    defaults = settings(False)
    drafted: Counter[str] = Counter()
    waiting: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    houses = 0
    whole = 0
    for folder in sorted((run_dir / "houses").iterdir()):
        path = folder / "gather.json"
        if not path.is_file():
            continue
        houses += 1
        gather = json.loads(path.read_text("utf-8"))
        lidar = gather.get("lidar") if isinstance(gather.get("lidar"), dict) else {}
        shell = lidar.get("shell")
        if isinstance(shell, dict) and shell.get("method") is not None:
            drafts, skipped = md.exterior_drafts(
                shell_source(folder.name, lidar, shell),
                {},
                {},
                cut_roof=defaults.measure_drafts_cut_roof,
                size_check=defaults.measure_drafts_size_check,
                wall_height=defaults.measure_drafts_wall_height,
            )
        else:
            drafts, skipped = {}, dict.fromkeys(md.EXTERIOR_ERROR_PCT, "no shell at this address")
        for label in md.EXTERIOR_ERROR_PCT:
            if label in drafts:
                drafted[label] += 1
            else:
                waiting[label] += 1
                reasons[f"{label}: {skipped.get(label, 'not drafted')[:80]}"] += 1
        whole += len(drafts) == len(md.EXTERIOR_ERROR_PCT)
    return {
        "houses": houses,
        "all_three_drafted": whole,
        "drafted": dict(drafted),
        "waiting": dict(waiting),
        "waiting_rows": sum(waiting.values()),
        "rows": houses * len(md.EXTERIOR_ERROR_PCT),
        "reasons": dict(reasons.most_common()),
    }


def markdown(doc: Mapping[str, Any]) -> str:
    lines = ["# No formula fallback: rows changed on stored data", ""]
    for e in doc.get("exports", []):
        lines += [
            f"## {e['path']}",
            "",
            f"study {e['study_id']} revision {e['revision']}: {e['outside_rows']} outside rows",
            "",
            *[f"* {k}: {v}" for k, v in e["outcomes"].items()],
            f"* waiting rows carried ${e['dollars_waiting']} of ${e['priced_total']} "
            f"({e['share_waiting_pct']} %)",
            "",
        ]
    cov = doc.get("coverage")
    if cov:
        lines += [
            "## Coverage houses",
            "",
            f"{cov['houses']} houses, all three rows drafted on {cov['all_three_drafted']}; "
            f"drafted {cov['drafted']}; waiting {cov['waiting']} "
            f"({cov['waiting_rows']} of {cov['rows']} rows)",
            "",
            *[f"* {k}: {v}" for k, v in cov["reasons"].items()],
            "",
        ]
    return "\n".join(lines) + "\n"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    p.add_argument("--exports", nargs="*", type=Path, default=[])
    p.add_argument("--coverage", type=Path, default=None, help="EVAL_REPORT 159's run1 folder")
    p.add_argument("--out", type=Path, required=True)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    rec = record.EvalRun.begin(
        args.out, harness=__name__, args=args, component=COMPONENT, version=VERSION
    )
    doc: dict[str, Any] = {"exports": []}
    for path in args.exports:
        rec.input(path.parent.parent.name + "/" + path.name, path)
        result = replay_export(json.loads(path.read_text("utf-8")))
        result["path"] = str(path)
        doc["exports"].append(result)
        other = result["outcomes"].get("other", 0)
        rec.case(str(path), "passed" if other == 0 else "failed", detail=result["outcomes"])
    if args.coverage is not None:
        rec.input("coverage", args.coverage / "gathers.json")
        doc["coverage"] = coverage_houses(args.coverage)
        rec.case("coverage", "passed", detail={k: doc["coverage"][k] for k in ("drafted",)})
    (args.out / "no_formula_fallback.json").write_text(json.dumps(doc, indent=1) + "\n", "utf-8")
    (args.out / "no_formula_fallback.md").write_text(markdown(doc), encoding="utf-8")
    print(markdown(doc))
    rec.finish({"exports": len(doc["exports"]), "coverage": "coverage" in doc})
    return 0


if __name__ == "__main__":
    sys.exit(main())
