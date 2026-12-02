"""``evals.site_items``: rows per site label against the items they are, and what each rule
leaves the engineer to do (EVAL_REPORT 119). The harness is checked on its synthetic property,
whose answers can be worked out by hand."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from basis.domain import site_items
from evals import site_items as harness
from evals.site_items import Score, SiteRow, score


def rows(*spec: tuple[str, str, str]) -> list[SiteRow]:
    return [SiteRow(uuid.uuid4(), key, group, material) for key, group, material in spec]


ONE_DRIVE = {"labels": {"driveway": {"schedule_lines": 1, "items": {"drive": ["*"]}}}}
TWO_FENCES = {
    "labels": {"fence": {"schedule_lines": 1, "items": {"front": ["Front"], "back": ["*"]}}}
}


def test_one_driveway_in_four_groups_under_each_alternative() -> None:
    drive = rows(
        ("driveway", "Street", "asphalt"),
        ("driveway", "Front", "concrete"),
        ("driveway", "Side", "concrete"),
        ("driveway", "Parking", "asphalt"),
    )
    # Today: four rows wait, three are removed, three photo groups lose the line.
    assert score(drive, ONE_DRIVE, "removal") == Score(4, 1, 4, 3, 0, 3)
    # Suggested: four still wait, three confirmations, nothing lost.
    assert score(drive, ONE_DRIVE, "suggest") == Score(4, 1, 4, 3, 0, 0)
    # Once: one row waits and the engineer does nothing.
    assert score(drive, ONE_DRIVE, "once") == Score(4, 1, 1, 0, 0, 0)
    # By material: the asphalt and the concrete rows stay apart, one merge left.
    assert score(drive, ONE_DRIVE, "once by material") == Score(4, 1, 2, 1, 0, 0)


def test_two_real_fences_cost_the_once_rule_a_split() -> None:
    fences = rows(("fence", "Front", "wood"), ("fence", "Back", "wood"), ("fence", "Side", "wood"))
    assert score(fences, TWO_FENCES, "removal") == Score(3, 2, 3, 1, 0, 1)
    # Once folds all three on the front fence: the back fence is split off (one action) and
    # the side row, which is the back fence too, is merged into it (another).
    assert score(fences, TWO_FENCES, "once") == Score(3, 2, 1, 3, 2, 0)
    assert score(fences, TWO_FENCES, "suggest") == Score(3, 2, 3, 1, 0, 0)


def test_a_suggested_label_is_scored_as_a_suggestion_under_once() -> None:
    porch = rows(("porch", "Front", "wood"), ("porch", "Side", "wood"))
    truth = {"labels": {"porch": {"schedule_lines": 1, "items": {"porch": ["*"]}}}}
    assert score(porch, truth, "once") == score(porch, truth, "suggest") == Score(2, 1, 2, 1, 0, 0)


def test_the_truth_names_groups_and_a_star_takes_the_rest() -> None:
    truth = {"labels": {"concrete_pad": {"items": {"slab": ["Shed"], "pad": ["*"]}}}}
    assert harness.item_of(truth, "concrete_pad", "Shed") == "slab"
    assert harness.item_of(truth, "concrete_pad", "Rear") == "pad"
    assert harness.item_of(truth, "patio", "Rear") is None
    assert (
        harness.item_of({"labels": {"deck": {"items": {"deck": ["Rear"]}}}}, "deck", "Front")
        is None
    )


def test_the_schedule_reading_makes_every_row_of_a_carried_label_one_line() -> None:
    truth = {
        "version": 3,
        "labels": {
            "fence": {"schedule_lines": 1, "items": {"front": ["Front"], "back": ["*"]}},
            "patio": {"schedule_lines": None, "items": {"slab": ["*"]}},
        },
    }
    read = harness.schedule_truth(truth)
    assert set(read["labels"]) == {"fence"} and read["version"] == 3
    assert harness.item_of(read, "fence", "Front") == harness.item_of(read, "fence", "Back")


def test_the_table_sums_the_runs_and_names_the_labels_with_no_truth() -> None:
    runs, truth = harness.synthetic()
    lines, unlabelled = harness.table(runs, truth)
    by = {line["label"]: line for line in lines}
    assert unlabelled == [] and set(by) == {"driveway", "fence", "patio", "porch"}
    assert (by["driveway"]["rows"], by["driveway"]["rows per run"]) == (5, "2 to 3")
    assert by["driveway"]["rule"] == "once" and by["porch"]["rule"] == "suggested"
    assert by["driveway"]["removal"] == {
        "waiting": 5,
        "actions": 3,
        "wrong_merges": 0,
        "links_lost": 3,
    }
    assert by["driveway"]["once"] == {
        "waiting": 2,
        "actions": 0,
        "wrong_merges": 0,
        "links_lost": 0,
    }
    assert by["fence"]["once"]["wrong_merges"] == 1  # the front and the back fence of run a
    _, missing = harness.table(runs, {"labels": {}})
    assert missing == ["driveway", "fence", "patio", "porch"]
    text = harness.markdown(lines)
    assert text.count("\n") == len(lines) + 2 and text.splitlines()[-1].startswith("| all |")


def asset(label: str, group: str, **more: Any) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "component_id": str(uuid.uuid4()),
        "label": label,
        "room_name": group,
        "room_type": "exterior",
        "material": None,
        "unit": "EA",
        "total": None,
        "takeoff_inputs": {},
        **more,
    }


def test_the_site_rows_of_an_export_and_a_revision_that_is_not_a_before() -> None:
    document = {
        "assets": [
            asset("driveway", "Front", material="asphalt"),
            asset("fencing", "Rear"),  # not a takeoff key of the rule: left out
            asset("window", "Front", total="480.00"),
            {**asset("roof", "Front"), "component_id": None},
            asset("patio", "Rear"),
        ]
    }
    found = harness.site_rows(document)
    assert [(r.key, r.group, r.material) for r in found] == [
        ("driveway", "Front", "asphalt"),
        ("patio", "Rear", "unknown"),
    ]
    assert not harness.already_merged(document)
    document["assets"][0]["takeoff_inputs"] = {site_items.ITEM_INPUT: {"role": "carrier"}}
    assert harness.already_merged(document)


def test_counted_priced_labels_seen_from_several_groups_are_reported() -> None:
    document = {
        "assets": [
            asset("ac_condenser", "Side", total="3100.00"),
            asset("ac_condenser", "Rear", total="3100.00"),
            asset("shed", "Rear", total="7000.00"),  # one group: not reported
            asset("porch", "Front"),  # unpriced, and a site label
            asset("window", "Front", total="480.00", room_type="kitchen"),
            asset("window", "Rear", total="480.00"),
        ]
    }
    assert dict(harness.counted_in_several_groups(document)) == {"ac_condenser": 2}


def test_the_dry_run_prints_both_readings_and_a_run_refuses_a_merged_revision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "physical items" in out and "engineer's schedule" in out and "| driveway | once |" in out
    assert harness.main([]) == 2  # nothing to read
    truth = tmp_path / "site_items_v1.json"
    truth.write_text(json.dumps(ONE_DRIVE))
    merged = tmp_path / "rev-2.json"
    row = asset("driveway", "Front", takeoff_inputs={site_items.ITEM_INPUT: {"role": "carrier"}})
    merged.write_text(json.dumps({"assets": [row]}))
    assert harness.main(["--truth", str(truth), f"r={merged}"]) == 2
    before = tmp_path / "rev-1.json"
    before.write_text(json.dumps({"assets": [asset("driveway", g) for g in ("A", "B", "C")]}))
    assert harness.main(["--truth", str(truth), f"r={before}"]) == 0
    assert "| driveway | once | 1 | 3 | 3 | 1 | 1 | 3 / 2 / 0 / 2 |" in capsys.readouterr().out
