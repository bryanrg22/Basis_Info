"""``evals.outside_views``: the outside count of an item several outside photo groups show,
under each way of counting, against the truth's range (EVAL_REPORT 121). Checked on rows,
boxes and run directories whose answers can be worked out by hand."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from basis.domain import counted_items as ci
from evals import outside_views as harness
from evals.counted_items import CountedRow
from evals.outside_views import (
    ELEVATIONS,
    LARGEST,
    MERGED,
    SLICES_ADDED,
    SUM,
    is_elevation_view,
    priced,
    read_reading,
    rule_counts,
    run_counts,
)

TRUTH: dict[str, Any] = {
    "labels": {
        "window": {"count": 10, "low": 9, "high": 11},
        "outdoor_lighting": {"count": 4, "low": 3, "high": 5},
    }
}
KEYS = frozenset(TRUTH["labels"])


def rows(*spec: tuple[str, str, str | None, int]) -> list[CountedRow]:
    return [
        CountedRow(uuid.uuid4(), key, group, ci.side_of(room), n, Decimal(n * 100))
        for key, group, room, n in spec
    ]


def test_a_group_named_for_a_side_of_the_building_is_an_elevation_view() -> None:
    for name in (
        "Property Front",
        "Property Left Side",
        "Property Right Side",
        "Property Rear",
        "Rear Elevation",
        "Back of house",
        "x_property_left_side",
        "North wall",
        "FRONT",
    ):
        assert is_elevation_view(name), name
    for name in (
        "Parking Lot",
        "Gas Meter",
        "Electrical Meter",
        "AC Condenser",
        "Signage",
        "Address",
        "Ingress-Egress",
        "Shed",
        "Sideboard",  # "side" inside a word
        "Frontage",
        "Backyard",
        "",
    ):
        assert not is_elevation_view(name), name


def test_the_three_rules_on_one_label() -> None:
    groups = {"Property Front": 4, "Property Rear": 2, "Left Side": 2, "Driveway": 4, "Meter": 1}
    assert rule_counts(groups) == {SUM: 13, LARGEST: 4, ELEVATIONS: 8}
    assert rule_counts({}) == {SUM: 0, LARGEST: 0, ELEVATIONS: 0}
    # No group is named for a side: the elevation rule has nothing to count, and says 0.
    assert rule_counts({"Meter": 3})[ELEVATIONS] == 0


def test_once_prices_an_opening_on_its_larger_side_and_anything_else_on_both() -> None:
    assert priced("window", 8, 9) == 9 and priced("window", 12, 9) == 12
    assert priced("garage_door", 1, 1) == 1
    assert priced("outdoor_lighting", 4, 1) == 5


def test_a_runs_rows_are_split_by_side_and_a_row_in_no_room_is_left_out() -> None:
    counts = run_counts(
        rows(
            ("window", "Property Front", "exterior", 4),
            ("window", "Property Front", "exterior", 1),  # a second row of one group adds
            ("window", "Parking Lot", "parking", 3),
            ("window", "Bed", "bedroom", 2),
            ("window", "Kitchen", "kitchen", 1),
            ("window", "", None, 7),
            ("outdoor_lighting", "Property Rear", "exterior", 2),
        )
    )
    assert counts.outside == {
        "window": {"Property Front": 5, "Parking Lot": 3},
        "outdoor_lighting": {"Property Rear": 2},
    }
    assert counts.inside == {"window": 3}


def test_verified_boxes_are_counted_per_file_name_group_for_verified_labels_only() -> None:
    document = {
        "images": [
            {
                "file": "04_Property Front.JPG",
                "verified": ["window", "outdoor_lighting"],
                "boxes": [{"label": "window"}] * 3 + [{"label": "outdoor_lighting"}],
            },
            {
                "file": "05_Property Front.JPG",  # the same group by file name
                "verified": ["window"],
                # a light the file does not say was verified on this photograph: not counted
                "boxes": [{"label": "window"}] * 2 + [{"label": "outdoor_lighting"}],
            },
            {"file": "12_Gas Meter.JPG", "verified": ["window"], "boxes": [{"label": "window"}]},
            {
                "file": "20_1st Floor Hall.JPG",
                "verified": ["window"],
                "boxes": [{"label": "window"}],
            },
        ]
    }
    files = [i["file"] for i in document["images"]]
    outside = harness.files_in_range(files, "01-13")
    assert outside == {"04_Property Front.JPG", "05_Property Front.JPG", "12_Gas Meter.JPG"}
    assert harness.files_in_range(files, "4, 20_1st Floor Hall.JPG") == {
        "04_Property Front.JPG",
        "20_1st Floor Hall.JPG",
    }
    boxes = harness.box_counts(document, outside, KEYS)
    assert boxes == {
        "window": {"x_property_front": 5, "x_gas_meter": 1},
        "outdoor_lighting": {"x_property_front": 1},
    }
    assert rule_counts(boxes["window"]) == {SUM: 6, LARGEST: 5, ELEVATIONS: 5}


def reading_dir(tmp_path: Path, raw: list[dict[str, Any]] | None, **run: Any) -> Path:
    directory = tmp_path / "reading"
    directory.mkdir()
    (directory / "room_inventory.json").write_text(
        json.dumps(
            {
                "x_property_front": {"repeats": [{"window": 6}, {"window": 7, "siding": 1}]},
                "x_shed": {"repeats": [{"window": 1}, {"window": 1}]},
                "1_kitchen": {"repeats": [{"window": 2}, {"window": 3}]},
            }
        )
    )
    if raw is not None:
        (directory / "room_raw.jsonl").write_text("\n".join(json.dumps(r) for r in raw) + "\n")
    if run:
        (directory / "run.json").write_text(json.dumps(run))
    return directory


def call(*objects: tuple[str, int]) -> dict[str, Any]:
    return {"response": {"objects": [{"label": label, "count": n} for label, n in objects]}}


def test_a_reading_merged_and_with_its_slices_added(tmp_path: Path) -> None:
    raw = [
        # Repeat 1: the front group took two calls (4 and 6 windows; the run kept the 6).
        {
            "room_id": "x_property_front",
            "repeat": 1,
            "calls": [call(("window", 4)), call(("window", 6))],
        },
        {
            "room_id": "x_shed",
            "repeat": 1,
            "calls": [],
            "objects": [{"label": "window", "count": 1}],
        },
        {"room_id": "1_kitchen", "repeat": 1, "calls": [call(("window", 2))]},
        # Repeat 2: 5 and 7, two entries of a label in one call adding up.
        {
            "room_id": "x_property_front",
            "repeat": 2,
            "calls": [call(("window", 3), ("window", 2)), call(("window", 7), ("siding", 1))],
        },
        {"room_id": "x_shed", "repeat": 2, "calls": [call(("window", 1))]},
    ]
    directory = reading_dir(
        tmp_path,
        raw,
        spent_usd=0.25,
        models_reported=["gpt-6-luna"],
        prompts={"room_inventory": "room_inventory/v3", "photo_overlap": None},
    )
    reading = read_reading("r", directory, frozenset({"x_property_front", "x_shed"}), KEYS)
    assert reading.repeats == [
        {"outdoor_lighting": 0, "window": 7},
        {"outdoor_lighting": 0, "window": 8},
    ]
    assert [r["window"] for r in reading.inside] == [2, 3]
    assert reading.split
    assert [r["window"] for r in reading.slices_added()] == [4 + 6 + 1, 5 + 7 + 1]
    assert (reading.cost_usd, reading.models, reading.prompts) == (
        0.25,
        ["gpt-6-luna"],
        ["room_inventory/v3"],
    )
    # No ledger in the directory: tokens and seconds are not recorded, and are not made up.
    assert (reading.input_tokens, reading.output_tokens, reading.seconds, reading.calls) == (
        None,
        None,
        None,
        None,
    )


def test_a_reading_of_one_call_per_room_has_no_slices_to_add(tmp_path: Path) -> None:
    raw = [
        {"room_id": "x_property_front", "repeat": 1, "calls": [call(("window", 6))]},
        {"room_id": "x_shed", "repeat": 1, "calls": [call(("window", 1))]},
    ]
    reading = read_reading(
        "r", reading_dir(tmp_path, raw), frozenset({"x_property_front", "x_shed"}), KEYS
    )
    assert not reading.split and reading.slices_added() == []


def test_a_call_with_no_stored_answer_is_not_added_as_if_it_were_zero(tmp_path: Path) -> None:
    raw = [
        {
            "room_id": "x_property_front",
            "repeat": 1,
            "calls": [call(("window", 4)), {"response": None}],
            "objects": [{"label": "window", "count": 6}],
        }
    ]
    reading = read_reading("r", reading_dir(tmp_path, raw), frozenset({"x_property_front"}), KEYS)
    # The room's merged objects stand in as one slice; nothing is claimed about the split.
    assert not reading.split and reading.slices[0]["window"] == [6]


def test_a_reading_with_no_raw_file_and_one_with_a_ledger(tmp_path: Path) -> None:
    directory = reading_dir(tmp_path, None)
    reading = read_reading("r", directory, frozenset({"x_property_front"}), KEYS)
    assert [r["window"] for r in reading.repeats] == [6, 7]
    assert reading.slices == [] and reading.cost_usd is None
    rows_ = [
        {"cost_usd": "0.010", "input_tokens": 9000, "output_tokens": 700, "latency_ms": 12000},
        {"cost_usd": "0.020", "input_tokens": 9100, "output_tokens": 900, "latency_ms": None},
    ]
    (directory / "llm_calls.jsonl").write_text("\n".join(json.dumps(r) for r in rows_) + "\n")
    reading = read_reading("r", directory, frozenset({"x_property_front"}), KEYS)
    assert (reading.calls, reading.cost_usd, reading.input_tokens, reading.output_tokens) == (
        2,
        0.03,
        18100,
        1600,
    )
    assert reading.seconds == 12.0


def test_the_table_scores_every_way_against_the_range(tmp_path: Path) -> None:
    runs = {
        "a": run_counts(
            rows(
                ("window", "Property Front", "exterior", 6),
                ("window", "Rear", "exterior", 4),
                ("window", "Meter", "exterior", 3),
                ("window", "Bed", "bedroom", 8),
            )
        ),
        "b": run_counts(
            rows(("window", "Property Front", "exterior", 5), ("window", "Bed", "bedroom", 9))
        ),
    }
    raw = [
        {
            "room_id": "x_property_front",
            "repeat": 1,
            "calls": [call(("window", 4)), call(("window", 6))],
        },
        {
            "room_id": "x_property_front",
            "repeat": 2,
            "calls": [call(("window", 5)), call(("window", 7))],
        },
    ]
    reading = read_reading("r", reading_dir(tmp_path, raw), frozenset({"x_property_front"}), KEYS)
    lines = harness.table(TRUTH, runs, {"window": {"x_property_front": 12}}, [reading])
    by = {(row["label"], row["source"], row["way"]): row for row in lines}
    # Run a: 13 summed (over 11 by 18.2 %), 6 largest, 10 from the elevation views.
    assert by[("window", "recorded runs, outside", SUM)]["counts"] == [13, 5]
    assert by[("window", "recorded runs, outside", SUM)]["outside_range_pct"] == [18.2, -44.4]
    assert by[("window", "recorded runs, outside", LARGEST)]["counts"] == [6, 5]
    elevations = by[("window", "recorded runs, outside", ELEVATIONS)]
    assert elevations["counts"] == [10, 5] and (elevations["inside"], elevations["of"]) == (1, 2)
    # Priced: an opening on its larger side, with the run's own inside count.
    assert by[("window", "recorded runs, priced", ELEVATIONS)]["counts"] == [10, 9]
    assert by[("window", "recorded runs, priced", ELEVATIONS)]["inside"] == 2
    assert by[("window", "verified boxes", SUM)]["counts"] == [12]
    assert by[("window", "reading r, outside", MERGED)]["counts"] == [6, 7]
    assert by[("window", "reading r, outside", SLICES_ADDED)]["counts"] == [10, 12]
    assert by[("window", "reading r, outside", SLICES_ADDED)]["outside_range_pct"] == [0.0, 9.1]
    # A reading is priced against every run's inside count: 2 repeats x 2 runs.
    assert by[("window", "reading r, priced", MERGED)]["counts"] == [8, 9, 8, 9]
    # A label with no row anywhere is scored as 0, under the range, not skipped.
    assert by[("outdoor_lighting", "recorded runs, outside", SUM)]["outside_range_pct"] == [
        -100.0,
        -100.0,
    ]
    text = harness.markdown(lines, TRUTH)
    assert (
        "| window (9 to 11) | recorded runs, outside | sum of the outside groups | 5 to 13 " in text
    )
    assert "| -44.4 to +18.2% | 0 of 2 |" in text
    costs = harness.markdown_readings([reading])
    assert "| r | not recorded | not recorded | 2 | not recorded | not recorded |" in costs


def test_the_made_up_house_and_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    # Ten windows: 15 summed, 4 in the largest view, 10 from the four elevation views.
    assert (
        "| window (10) | recorded runs, outside | sum of the outside groups | 15 | +50% | 0 of 1 |"
        in out
    )
    assert "| recorded runs, outside | elevation views only | 10 | 0% | 1 of 1 |" in out
    assert "| recorded runs, priced | largest outside group | 9 | -10% | 0 of 1 |" in out
    assert harness.main([]) == 2
    assert "give --truth" in capsys.readouterr().err


def test_the_command_reads_exports_boxes_and_readings_and_leaves_a_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BASIS_EVAL_DATA_DIR", raising=False)
    truth = tmp_path / "counted_items_v9.json"
    truth.write_text(json.dumps(TRUTH))
    export = tmp_path / "rev-1.json"
    export.write_text(
        json.dumps(
            {
                "assets": [
                    {
                        "id": str(uuid.uuid4()),
                        "component_id": str(uuid.uuid4()),
                        "label": "window",
                        "unit": "EA",
                        "quantity": "6.00",
                        "total": "600.00",
                        "room_name": name,
                        "room_type": room,
                    }
                    for name, room in (("Property Front", "exterior"), ("Gas Meter", "exterior"))
                ]
            }
        )
    )
    boxes = tmp_path / "detection_boxes_v9.json"
    boxes.write_text(
        json.dumps(
            {
                "images": [
                    {"file": "04_Front.JPG", "verified": ["window"], "boxes": [{"label": "window"}]}
                ]
            }
        )
    )
    directory = reading_dir(tmp_path, None, spent_usd=0.5)
    out = tmp_path / "record"
    code = harness.main(
        [
            f"run1={export}",
            "--truth",
            str(truth),
            "--boxes",
            str(boxes),
            "--outside-files",
            "01-13",
            "--reading",
            f"stored={directory}",
            "--outside-rooms",
            "x_property_front,x_shed",
            "--out",
            str(out),
        ]  # fmt: skip
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "| recorded runs, outside | sum of the outside groups | 12 | +9.1% | 0 of 1 |" in printed
    assert "| recorded runs, outside | elevation views only | 6 | -33.3% | 0 of 1 |" in printed
    assert "| verified boxes | sum of the outside groups | 1 |" in printed
    assert "| reading stored, outside | as the run merged it | 7 to 8 |" in printed
    assert "| stored | not recorded | not recorded | 2 | not recorded | $0.5000 |" in printed
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["harness"]["module"] == "evals.outside_views"
    assert (manifest["tree"]["component"], manifest["tree"]["version"]) == ("outside_views", "v1")
    summary = manifest["summary"]
    assert summary["runs"]["run1"]["outside"] == {"window": {"Property Front": 6, "Gas Meter": 6}}
    assert summary["boxes"] == {"window": {"x_front": 1}}
    assert summary["readings"][0]["repeats"][0]["window"] == 7
    results = json.loads((out / "results.json").read_text())
    assert results["summary"]["total"] == 2 and results["summary"]["passed"] == 2
