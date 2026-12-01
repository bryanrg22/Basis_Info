"""``evals.row_order``: two exports of one study compared row by row (EVAL_REPORT 118).

* rows pair by the lineage their takeoffs record, or by a pairs file and, for a concealed row,
  its label; ids are read as the rows they name, so the same content under other ids is the
  same content;
* another carrying row, a moved cent, a reordered list and a swapped report line are each
  counted where they belong, and the lineage key itself is never a difference;
* the dry run files its record and passes on its two synthetic pairs.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from evals import row_order
from evals.row_order import LINEAGE, ORDERED_AS, compare, pair, same_content, synthetic
from tests.unit.report.support import export


def with_ids(document: dict[str, Any], block: int) -> dict[str, Any]:
    """The synthetic export with real ids (the harness reads an id by its shape): asset
    ``aN`` and its component under ids of ``block``."""
    text = json.dumps(document)
    for asset in document["assets"]:
        n = int(asset["id"][1:])
        text = text.replace(f'"c-{asset["id"]}"', f'"{block:08x}-0000-4000-9000-{n:012x}"')
        text = text.replace(f'"{asset["id"]}"', f'"{block:08x}-0000-4000-8000-{n:012x}"')
    out: dict[str, Any] = json.loads(text)
    return out


def aid(n: int, block: int = 2) -> str:
    return f"{block:08x}-0000-4000-8000-{n:012x}"


def original() -> dict[str, Any]:
    return with_ids(export(), 1)


def renamed(document: dict[str, Any] | None = None) -> dict[str, Any]:
    """The export under other asset and component ids (every mention replaced)."""
    text = json.dumps(document if document is not None else original())
    out: dict[str, Any] = json.loads(text.replace('"00000001-0000-4000-', '"00000002-0000-4000-'))
    return out


def stamped(document: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(document)
    for asset in out["assets"]:
        asset["takeoff_inputs"] = {**asset["takeoff_inputs"], LINEAGE: f"root-{asset['id'][-2:]}"}
    return out


def test_the_same_content_under_other_ids_is_the_same_content() -> None:
    one = stamped(original())
    two = renamed(one)
    result = compare(one, two)
    assert result["paired"] == result["assets_a"] == 8 and result["paired_by"] == "lineage"
    assert same_content(result), result
    assert result["report_lines_a"] == result["report_lines_b"] == 5
    assert result["report_lines_differing"] == 0 and result["totals_equal"] is True


def test_rows_without_lineage_pair_by_the_pairs_file_and_concealed_rows_by_label() -> None:
    one = original()
    two = renamed(one)
    pairs = {
        a["component_id"].replace("00000001", "00000002", 1): a["component_id"]
        for a in one["assets"]
        if a["component_id"]
    }
    assert len(pair(one, two)) == 1  # the concealed row alone, by its label
    assert len(pair(one, two, pairs)) == 8
    result = compare(one, two, pairs)
    assert result["paired_by"] == "pairs file" and same_content(result)
    # A row built before the lineage was recorded is the same row with it.
    assert same_content(compare(one, renamed(stamped(one)), pairs))


def test_copies_of_rows_without_lineage_pair_by_the_asset_each_copies() -> None:
    one = original()
    two = renamed(one)
    for asset, source in zip(two["assets"], one["assets"], strict=True):
        asset["takeoff_inputs"] = {**asset["takeoff_inputs"], ORDERED_AS: source["id"]}
    result = compare(one, two)
    assert result["paired"] == 8 and result["paired_by"] == "the asset each row copies"
    assert same_content(result), result
    # A copy of the copy names the same first asset.
    three = json.loads(json.dumps(two).replace('"00000002-0000-4000-', '"00000003-0000-4000-'))
    assert same_content(compare(two, three)) and same_content(compare(one, three))


def test_each_difference_is_counted_where_it_belongs() -> None:
    one = stamped(original())
    # Another row carries the landscaping: its quantity and dollars move, three rows name it.
    two = renamed(one)
    site = {a["id"]: a for a in two["assets"] if a["label"] == "landscaping"}
    was, now = site[aid(3)], site[aid(4)]
    now.update(quantity=was["quantity"], unit=was["unit"], total=was["total"])
    now["takeoff_inputs"] = {LINEAGE: now["takeoff_inputs"][LINEAGE]}
    was.update(quantity="0", total="0.00")
    was["takeoff_inputs"] = {LINEAGE: was["takeoff_inputs"][LINEAGE], "measured_with_asset": aid(4)}
    site[aid(5)]["takeoff_inputs"]["measured_with_asset"] = aid(4)
    for row in two["summary"]["basis"]["allocation"]["assets"]:
        if row["asset_id"] == aid(3):
            row.update(rcn="0.00", allocated="0.00")
        elif row["asset_id"] == aid(4):
            row.update(rcn="3500.00", allocated="3000.00")
    result = compare(one, two)
    assert (result["rows_quantity_or_price"], result["rows_carrying_row"]) == (2, 3)
    assert result["rows_differing"] == 3 and result["rows_allocation"] == 2
    assert result["report_lines_differing"] == 1 and result["totals_equal"] is True
    assert not same_content(result)
    # A list in another order: positions, and nothing else.
    three = renamed(one)
    three["assets"] = list(reversed(three["assets"]))
    result = compare(one, three)
    assert result["positions_assets"] == 8 and result["rows_differing"] == 0
    assert not same_content(result)
    # A cent on another row.
    four = renamed(one)
    rows = four["summary"]["basis"]["allocation"]["assets"]
    rows[0]["allocated"], rows[1]["allocated"] = "999.99", "800.01"
    result = compare(one, four)
    assert result["rows_allocation"] == 2 and result["rows_differing"] == 0


def test_a_row_missing_from_one_export_is_not_the_same_content() -> None:
    one = stamped(original())
    two = renamed(one)
    two["assets"] = two["assets"][:-1]
    result = compare(one, two)
    assert result["paired"] == 7 and not same_content(result)


def test_the_dry_run_passes_and_leaves_its_record(tmp_path: Path) -> None:
    out = tmp_path / "run"
    assert row_order.main(["--dry-run", "--out", str(out)]) == 0
    results = json.loads((out / "results.json").read_text())
    assert [c["outcome"] for c in results["cases"]] == ["passed", "passed"]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.row_order"
    carried = compare(synthetic(), synthetic(carrier=1, ids="b"))
    assert carried["rows_carrying_row"] == 2 and carried["report_lines_differing"] is None


def test_two_exports_from_files(tmp_path: Path) -> None:
    one = stamped(original())
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(one))
    b.write_text(json.dumps(renamed(one)))
    out = tmp_path / "run"
    assert row_order.main([str(a), str(b), "--out", str(out)]) == 0
    run = json.loads((out / "run.json").read_text())
    assert run["same_content"] is True and run["result"]["paired"] == 8
