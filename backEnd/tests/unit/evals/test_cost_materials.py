"""``evals.cost_materials`` (EVAL_REPORT 117): the table summary, the audit of an export's
rows against the table, the three-way replay and its regression checks, on the runner's own
synthetic table and export (invented numbers; nothing paid, no private data).

The export has an asphalt driveway (1,000 SF), a brick one (500 SF), one of no known
material (200 SF) and ten wood windows; the table prices a driveway as concrete at 4.00 per
SF installed with an asphalt row at 1.00, and a window whatever it is made of.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from basis.domain.cost_table import parse_cost_table
from basis.domain.costs import MATERIAL_PRICINGS
from evals import cost_materials as cm
from evals.reprice_export import reprice

D = Decimal
TABLE = parse_cost_table(cm.DRY_TABLE)


def totals(document: dict[str, Any]) -> list[str | None]:
    return [a["total"] for a in document["assets"]]


def replay(
    materials: str, document: dict[str, Any] | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    return cm.replay_setup(
        "dry_run",
        document or cm.dry_document(),
        materials,  # type: ignore[arg-type]
        table=TABLE,
        supplement=None,
        rows=None,
        report=None,
        baseline=None,
    )


def test_the_table_summary_gives_ratios_never_prices() -> None:
    rows = {r["label"]: r for r in cm.table_rows(TABLE, ["asphalt", "brick", "concrete", "wood"])}
    drive = rows["driveway"]
    assert (drive["by_material"], drive["materials"], drive["assumption"]) == (
        True,
        ["concrete"],
        "4-inch concrete",
    )
    assert drive["variants"] == [
        {
            "key": "driveway@asphalt",
            "materials": ["asphalt"],
            "assumption": None,
            "source": "synthetic line 2",
            "ratio_to_label_row": 0.25,
        }
    ]
    assert drive["materials_without_a_row"] == ["brick", "wood"]
    window = rows["window"]
    assert (window["by_material"], window["variants"], window["materials_without_a_row"]) == (
        False,
        [],
        [],
    )
    assert not any(k in json.dumps(list(rows.values())) for k in ("total_incl_op", '"labor"'))


def test_the_audit_sorts_every_itemized_row_by_how_the_table_matches_it() -> None:
    found = cm.audit(cm.dry_document(), TABLE)
    assert (found["itemized"], found["priced"], found["no_row_for_label"]) == (4, 4, 0)
    assert found["priced_total"] == "7400.00"  # 1700 SF x 3.00 + 10 x 230.00
    assert {m: v["rows"] for m, v in found["by_match"].items()} == {
        "label": 1,
        "material": 1,
        "assumed": 1,
        "other": 1,
    }
    assert found["by_match"]["material"]["share_of_priced_dollars_pct"] == 40.54  # 3000 / 7400
    # The rows whose identified material is not the one their label's own row is for.
    assert found["off_assumption"] == [
        {
            "label": "driveway",
            "material": "asphalt",
            "now": "a row for the material",
            "rows": 1,
            "share_of_priced_dollars_pct": 40.54,
        },
        {
            "label": "driveway",
            "material": "brick",
            "now": "no row",
            "rows": 1,
            "share_of_priced_dollars_pct": 20.27,
        },
    ]
    assert (found["off_assumption_rows"], found["off_assumption_share_pct"]) == (2, 60.81)
    assert cm.withheld(cm.dry_document(), TABLE) == {
        "rows": 1,
        "share_of_priced_dollars_pct": 20.27,
    }


def test_a_concealed_row_a_land_row_and_a_label_with_no_row_are_set_aside() -> None:
    document = cm.dry_document()
    document["assets"][0]["takeoff_inputs"] = {"concealed": True}
    document["assets"][1]["bucket"] = "land"
    document["assets"][2]["label"] = "sidewalk"
    found = cm.audit(document, TABLE)
    assert (found["itemized"], found["no_row_for_label"]) == (2, 1)
    assert {m: v["rows"] for m, v in found["by_match"].items()} == {
        "label": 1,
        "material": 0,
        "assumed": 0,
        "other": 0,
    }


def test_the_three_setups_side_by_side() -> None:
    label, by_label = replay("label")
    flag, by_flag = replay("flag")
    strict, by_strict = replay("strict")
    # label: every driveway on the concrete row (4.00 installed), as before section 117.
    assert totals(by_label)[:3] == ["4000.00", "2000.00", "800.00"]
    assert (label["priced"], label["material_not_priced"], label["newly_flagged"]) == (4, 0, 0)
    assert label["by_match"] == {"label": 0, "material": 0, "assumed": 0, "other": 0}
    # flag: the asphalt driveway on its own row; the brick one on the concrete row, flagged.
    assert totals(by_flag)[:3] == ["1000.00", "2000.00", "800.00"]
    assert (flag["priced"], flag["material_not_priced"], flag["newly_flagged"]) == (4, 0, 2)
    assert flag["by_match"] == {"label": 1, "material": 1, "assumed": 1, "other": 1}
    reasons = [a["review_reason"] for a in by_flag["assets"]]
    assert reasons == [None, "cost:MATERIAL_MISMATCH", "cost:MATERIAL_ASSUMED", None]
    # strict: the brick driveway is not priced on the concrete row.
    assert totals(by_strict)[:3] == ["1000.00", None, "800.00"]
    assert (strict["priced"], strict["material_not_priced"], strict["newly_flagged"]) == (3, 1, 2)
    brick = by_strict["assets"][1]
    assert (brick["unit_cost"], brick["review_reason"]) == (None, "cost:MATERIAL_ROW_MISSING")
    assert brick["cost_source"] == (
        "missing: no cost row for 'driveway' in brick: the cost table prices it in "
        "concrete, asphalt"
    )
    # The window (a label priced whatever its material) is the same dollars in every setup,
    # and the 15-year share falls as the asphalt driveway leaves the concrete row.
    assert totals(by_label)[3] == totals(by_flag)[3] == totals(by_strict)[3]
    shares = [r["itemized_shares_pct"]["y15"] for r in (label, flag, strict)]
    assert shares[0] > shares[1] > shares[2]
    for after in (by_label, by_flag, by_strict):
        assert cm.unchanged_rows_changed(by_label, after, TABLE) == 0


def test_the_regression_check_catches_a_row_that_must_not_move() -> None:
    _, by_label = replay("label")
    _, by_strict = replay("strict")
    moved = json.loads(json.dumps(by_strict))
    moved["assets"][3]["total"] = "1.00"  # the window: its label is priced whatever the material
    assert cm.unchanged_rows_changed(by_label, moved, TABLE) == 1
    moved = json.loads(json.dumps(by_strict))
    moved["assets"][0]["total"] = "1.00"  # the asphalt driveway is meant to move
    assert cm.unchanged_rows_changed(by_label, moved, TABLE) == 0


def test_the_stored_base_check_reads_the_recorded_trail() -> None:
    document = cm.dry_document()
    assert cm.stored_base_differs(document, TABLE) is None  # no trail recorded

    def trail(row: str, unit_cost: str, basis: str = "installed") -> dict[str, Any]:
        return {"kind": "unit_price", "base": {"row": row, "unit_cost": unit_cost, "basis": basis}}

    document["assets"][0]["cost_trail"] = trail("driveway", "4")  # the row's Total Incl O&P
    document["assets"][1]["cost_trail"] = trail("driveway", "3", "bare")  # 2 + 1
    document["assets"][2]["cost_trail"] = trail("driveway", "9.99")  # the table changed since
    document["assets"][3]["cost_trail"] = trail("a_row_since_removed", "230")
    assert cm.stored_base_differs(document, TABLE) == 2
    document["assets"][2]["cost_trail"] = {"kind": "engineer_price", "base": None}
    document["assets"][3]["cost_trail"] = {"kind": "unpriced", "base": None}
    assert cm.stored_base_differs(document, TABLE) == 0


def engineer_document() -> dict[str, Any]:
    """The dry export with the asphalt driveway priced by the engineer at the asphalt line."""
    document = cm.dry_document()
    document["assets"][0].update(
        unit_cost="1.00",
        total="1000.00",
        cost_trail={"kind": "engineer_price", "override": {"unit_cost": "1.00"}},
    )
    return document


@pytest.mark.parametrize("materials", MATERIAL_PRICINGS)
def test_a_row_the_engineer_priced_is_never_repriced(materials: str) -> None:
    result, repriced = replay(materials, engineer_document())
    row = repriced["assets"][0]
    assert (row["unit_cost"], row["total"]) == ("1.00", "1000.00")
    assert row["cost_trail"]["kind"] == "engineer_price"
    assert (result["engineer_priced"], result["priced"]) == (1, 3 if materials == "strict" else 4)


def test_with_the_table_pricing_it_strict_arrives_at_the_engineers_dollars() -> None:
    """Section 117's check on the live study: where the engineer took the price from the
    book's line for the material, the material row gives the same dollars; the label's row
    does not."""
    common: dict[str, Any] = {
        "cost_table": TABLE,
        "state": None,
        "zip_code": None,
        "supplement": None,
        "cost_basis": "installed",
        "keep_engineer_prices": False,
    }
    by_label, changes = reprice(engineer_document(), materials="label", **common)
    assert (
        by_label["assets"][0]["total"] == "4000.00" and "engineer_priced" not in changes["counts"]
    )
    by_strict, _ = reprice(engineer_document(), materials="strict", **common)
    assert by_strict["assets"][0]["total"] == "1000.00"  # the engineer's 1.00 x 1,000 SF
    assert by_strict["assets"][0]["cost_trail"] is None  # a repriced row is not that pricing


def test_export_names() -> None:
    assert (
        cm.export_name(Path("a/live_2026-10-31_run4/export/rev-1.json")) == "live_2026-10-31_run4"
    )
    assert cm.export_name(Path("s/b20e2f51-6418-4b29/exports/rev-9.json")) == "b20e2f51 rev-9"
    assert cm.export_name(Path("somewhere/rev-3.json")) == "rev-3"


def test_the_dry_run_leaves_the_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASIS_EVAL_DATA_DIR", str(tmp_path / "data"))
    out = tmp_path / "run"
    assert cm.main(["--dry-run", "--out", str(out)]) == 0
    payload = json.loads((out / "cost_materials.json").read_text())
    assert [r["materials"] for r in payload["replay"]] == list(MATERIAL_PRICINGS)
    assert [r["material_not_priced"] for r in payload["replay"]] == [0, 0, 1]
    assert all(r["unchanged_rows_changed"] == 0 for r in payload["replay"])
    assert payload["audit"]["dry_run"]["off_assumption_rows"] == 2
    assert payload["engineer_shares_pct"] is None
    results = json.loads((out / "results.json").read_text())
    assert json.dumps(results).count('"passed"') >= 3 and '"failed"' not in json.dumps(
        [c["outcome"] for c in results["cases"]]
    )
    manifest = json.loads((out / "manifest.json").read_text())
    assert (manifest["tree"]["component"], manifest["tree"]["version"]) == ("cost_materials", "v1")


def test_without_exports_or_a_table_the_run_fails_and_says_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BASIS_EVAL_DATA_DIR", str(tmp_path / "data"))
    assert cm.main(["--out", str(tmp_path / "run")]) == 2
    assert "give the exports and --cost-table" in capsys.readouterr().err
