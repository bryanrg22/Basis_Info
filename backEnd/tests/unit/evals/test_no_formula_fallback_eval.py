"""The rows-changed harness (:mod:`evals.no_formula_fallback`, EVAL_REPORT 169) on a fabricated
export: a formula row waits, the second row of its label is measured with it, a lidar draft and
an engineer's quantity are kept, the dollars that stood on the formula are counted; and the run
leaves its record. No network, no model call; the figures are invented."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from evals import no_formula_fallback as nff

STUDY = str(uuid.uuid4())


def field(section: str, name: str, value: str) -> dict[str, Any]:
    return {"section": section, "field": name, "value_num": value, "source": "azure"}


def asset(label: str, source: str | None, total: str, room: str, **extra: Any) -> dict[str, Any]:
    inputs: dict[str, Any] = {"component": label, "count": 1, **extra}
    if source is not None:
        inputs["quantity_source"] = source
    return {
        "id": str(uuid.uuid4()),
        "component_id": str(uuid.uuid4()),
        "room_id": room,
        "label": label,
        "quantity": "100",
        "total": total,
        "takeoff_inputs": inputs,
    }


def export() -> dict[str, Any]:
    room = str(uuid.uuid4())
    return {
        "study_id": STUDY,
        "revision": 1,
        "rooms": [{"id": room, "room_type": "exterior", "floor": "1", "name": "Front"}],
        "extraction": [
            {
                "fields": [
                    field("improvements", "gla_sqft", "1800"),
                    field("improvements", "stories", "2"),
                    field("site", "area_sqft", "8000"),
                ]
            }
        ],
        "assets": [
            asset("roof", "appraisal_derived", "1000.00", room),
            asset("roof", "appraisal_derived", "0.00", room, measured_with_asset="x"),
            asset("siding", "draft", "800.00", room),
            asset("gutter", "engineer", "50.00", room),
            asset("landscaping", "appraisal_derived", "150.00", room),
            asset("door", None, "8000.00", room),
        ],
    }


def test_the_export_replays_row_by_row() -> None:
    got = nff.replay_export(export())
    assert got["outside_rows"] == 5  # the door is not one of them
    assert got["outcomes"] == {
        "waits for the engineer (was a formula)": 2,
        "measured with the waiting row, $0 (was $0 on the formula row)": 1,
        "kept: a measurement (the rule leaves it alone)": 2,
    }
    assert got["waiting_by_label"] == {"roof": 1, "landscaping": 1}
    # With the setting on, each formula row is the formula again.
    assert got["formula_rows_replayed_with_setting_on"] == 3
    # The fabricated quantities (100) are not the formulas' on this house: the check says so.
    assert got["formula_labels_other_quantity_with_setting_on"] == ["landscaping", "roof"]
    assert got["dollars_waiting"] == "1150.00" and got["priced_total"] == "10000.00"
    assert got["share_waiting_pct"] == 11.5
    rows = {(r["label"], r["recorded_with_row"]): r for r in got["rows"]}
    roof = rows[("roof", False)]
    assert roof["no_formula"]["missing_input"] == "roof_area"
    assert roof["formulas"]["quantity_source"] == "appraisal_derived"


def test_the_run_leaves_its_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BASIS_EVAL_DATA_DIR", str(tmp_path / "data"))
    path = tmp_path / "study" / "export" / "rev-1.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(export()), encoding="utf-8")
    out = tmp_path / "out"
    assert nff.main(["--exports", str(path), "--out", str(out)]) == 0
    doc = json.loads((out / "no_formula_fallback.json").read_text("utf-8"))
    assert len(doc["exports"]) == 1 and "coverage" not in doc
    assert (out / "manifest.json").is_file() and (out / "no_formula_fallback.md").is_file()
    results = json.loads((out / "results.json").read_text("utf-8"))
    assert results
    assert list((tmp_path / "data" / "verification" / nff.COMPONENT / nff.VERSION).iterdir())
