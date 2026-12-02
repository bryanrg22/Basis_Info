"""``evals.counted_items``: the units each counted label is priced at against the property's
count, under each rule (EVAL_REPORT 123). The harness is checked on rows whose answers can be
worked out by hand."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from basis.domain import counted_items as ci
from evals import counted_items as harness
from evals.counted_items import CountedRow, Priced, over_under, price

D = Decimal


def rows(*spec: tuple[str, str, str, int, int]) -> list[CountedRow]:
    return [
        CountedRow(uuid.uuid4(), key, group, ci.side_of(room), n, D(n * unit))
        for key, group, room, n, unit in spec
    ]


WINDOWS = rows(
    ("window", "Front", "exterior", 6, 500),
    ("window", "Side", "exterior", 4, 500),
    ("window", "Bed", "bedroom", 2, 500),
    ("window", "Kitchen", "kitchen", 1, 500),
)
TRUTH: dict[str, Any] = {
    "labels": {
        "window": {"count": 8, "low": 7, "high": 9},
        "ac_condenser": {"count": 1, "low": 1, "high": 1, "items": {"unit": ["*"]}},
        "electrical_panel": {
            "count": 2,
            "low": 2,
            "high": 2,
            "items": {"main": ["Meter"], "sub": ["*"]},
        },
    }
}


def test_windows_under_each_alternative() -> None:
    # Today: thirteen windows on four rows.
    assert price(WINDOWS, TRUTH, "per group")["window"] == Priced(13, D(6500), 4, 4, 0, 0)
    # Once: the ten outside, on one row; nothing for the engineer to confirm.
    assert price(WINDOWS, TRUTH, "once")["window"] == Priced(10, D(5000), 4, 1, 0, 0)
    # Suggested, every suggestion confirmed: the two inside rows fold, the outside rows stand.
    assert price(WINDOWS, TRUTH, "suggest")["window"] == Priced(10, D(5000), 4, 2, 2, 0)
    # Counted from inside whatever the sides say: three.
    assert price(WINDOWS, TRUTH, "once, inside")["window"] == Priced(3, D(1500), 4, 1, 0, 0)


def test_equipment_is_suggested_under_once_and_folded_only_by_the_variant() -> None:
    units = rows(
        ("ac_condenser", "Side", "exterior", 1, 3000),
        ("ac_condenser", "Meter", "exterior", 1, 3000),
        ("electrical_panel", "Meter", "exterior", 1, 2000),
        ("electrical_panel", "Rear", "exterior", 1, 2000),
    )
    once = price(units, TRUTH, "once")
    # Priced as they stand; one suggestion each, the panel's naming another physical item.
    assert once["ac_condenser"] == Priced(2, D(6000), 2, 2, 1, 0)
    assert once["electrical_panel"] == Priced(2, D(4000), 2, 2, 1, 1)
    # Answered as the truth says: the condenser confirmed, the two panels kept apart.
    answered = price(units, TRUTH, "once, answered")
    assert answered["ac_condenser"] == Priced(1, D(3000), 2, 1, 1, 0)
    assert answered["electrical_panel"] == Priced(2, D(4000), 2, 2, 1, 1)
    folded = price(units, TRUTH, "once, equipment folded")
    assert folded["ac_condenser"] == Priced(1, D(3000), 2, 1, 0, 0)
    assert folded["electrical_panel"] == Priced(1, D(2000), 2, 1, 0, 1)  # a wrong merge
    assert price(units, TRUTH, "per group")["ac_condenser"] == Priced(2, D(6000), 2, 2, 0, 0)


@pytest.mark.parametrize(
    ("units", "expected"), [(13, 44.4), (9, 0.0), (7, 0.0), (8, 0.0), (5, -28.6), (0, -100.0)]
)
def test_outside_the_range_is_a_percentage_of_the_bound_passed(units: int, expected: float) -> None:
    assert over_under(units, TRUTH["labels"]["window"]) == expected


def test_one_outside_group_reads_a_stored_prediction_per_repeat() -> None:
    prediction = {
        "x_grounds": {"repeats": [{"window": 8, "ac_condenser": 1}, {"window": 7, "roof": 1}]},
        "1_bed": {"repeats": [{"window": 2}, {"window": 9}]},
        "1_kitchen": {"repeats": [{"window": 1}]},
    }
    got = harness.one_group(prediction, frozenset({"x_grounds"}), frozenset(TRUTH["labels"]))
    # An opening on its larger side (8 against 3, then 7 against 9); equipment summed.
    assert got == [{"window": 8, "ac_condenser": 1}, {"window": 9}]
    # A single reading, as a live study's inventory is stored: rooms map straight to counts.
    flat = {"x_grounds": {"window": 5, "signage": 2}, "1_bed": {"window": 6}, "note": "text"}
    assert harness.one_group(flat, frozenset({"x_grounds"}), frozenset({"window"})) == [
        {"window": 6}
    ]


def test_the_rows_read_from_an_export_are_the_counted_priced_component_rows() -> None:
    def asset(**kw: Any) -> dict[str, Any]:
        return {
            "id": str(uuid.uuid4()),
            "component_id": "c",
            "label": "window",
            "room_name": "Front",
            "room_type": "exterior",
            "unit": "EA",
            "quantity": 3.0,
            "total": 900.0,
            **kw,
        }

    document = {
        "assets": [
            asset(),
            asset(room_type="bedroom", room_name="Bed", quantity="2.00", total="600.00"),
            asset(component_id=None),  # a row of the building model
            asset(unit="SF"),  # not counted
            asset(quantity="0.00", total="0.00"),  # folded already, or measured elsewhere
            asset(label="carpet"),  # not asked for
            asset(room_type=None, room_name=None),  # in no room: read, on no side
        ]
    }
    got = harness.counted_rows(document, frozenset({"window"}))
    assert [(r.group, r.side, r.count, r.total) for r in got] == [
        ("Front", "outside", 3, D("900.0")),
        ("Bed", "inside", 2, D("600.00")),
        ("", None, 3, D("900.0")),
    ]
    assert harness.study_total(document) == D("5100.00")  # five rows of 900, one of 600


def test_the_synthetic_property_by_hand(capsys: pytest.CaptureFixture[str]) -> None:
    assert harness.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    line = {
        (c[1].strip(), c[2].strip()): [x.strip() for x in c]
        for c in (row.split("|") for row in out.splitlines() if row.startswith("| "))
        if len(c) > 9
    }
    # Six windows: twelve priced today, eight under once (the two outside views overlap by two).
    assert line[("window", "per group")][6] == "12" and line[("window", "once")][6] == "8"
    assert line[("garage_door", "once")][6] == "1" and line[("garage_door", "once")][8] == "0%"
    assert line[("ac_condenser", "once")][6] == "2"
    assert line[("ac_condenser", "once, equipment folded")][6] == "1"
    assert line[("electrical_panel", "once, equipment folded")][-2] == "1"  # the wrong merge
    assert "| once | 8 to 10 | 4 to 6 | +4% | 3 | 1 |" in out
    assert "| per group | 8 to 10 | 8 to 10 | +9% | 0 | 0 |" in out


def test_a_run_writes_its_record_and_refuses_a_revision_already_folded(tmp_path: Path) -> None:
    truth = tmp_path / "counted_items_v0.json"
    truth.write_text(json.dumps({"version": 0, **TRUTH}))
    export = tmp_path / "rev-1.json"
    assets = [
        {
            "id": str(r.id),
            "component_id": "c",
            "label": r.key,
            "room_name": r.group,
            "room_type": "exterior" if r.side == "outside" else "bedroom",
            "unit": "EA",
            "quantity": r.count,
            "total": str(r.total),
        }
        for r in WINDOWS
    ]
    export.write_text(json.dumps({"assets": assets}))
    out = tmp_path / "run"
    assert harness.main(["--truth", str(truth), "--out", str(out), f"a={export}"]) == 0
    summary = json.loads((out / "run.json").read_text())
    assert summary["runs"] == {"a": 4}
    [by_run] = summary["per_run"]
    assert (by_run["units, per group"], by_run["units, once"]) == (13, 10)
    assert (by_run["rows, per group"], by_run["rows, once"]) == (4, 1)
    assert json.loads((out / "manifest.json").read_text())["status"] == "ok"
    assets[1]["takeoff_inputs"] = {"same_item": {"role": "with"}}
    export.write_text(json.dumps({"assets": assets}))
    assert harness.main(["--truth", str(truth), f"a={export}"]) == 2
    assert harness.main([]) == 2


def test_the_structure_replay_counts_an_opening_once_as_the_assets_step_does() -> None:
    """Found in review (EVAL_REPORT 123.7): one keyed lockset per exterior door found. The
    carrying row holds the property's doors and a folded row is the same door seen from the
    other side: the replay reads the carrying row's count and skips the folded row."""
    from evals.structure_replay import itemized_rows

    carrying = {
        "label": "exterior_door",
        "bucket": "39-year",
        "total": "628.24",
        "takeoff_inputs": {"count": 2, "own_count": 1, "counted_once": {"count": 2}},
    }
    folded = {
        "label": "exterior_door",
        "bucket": "39-year",
        "total": "0.00",
        "takeoff_inputs": {
            "count": 1,
            "measured_with_asset": "a",
            "same_item": {"role": "with", "asset": "a", "by": "basis"},
        },
    }
    apart = {"label": "exterior_door", "bucket": "39-year", "total": "900.00"}
    rows = itemized_rows([carrying, folded, {**apart, "takeoff_inputs": {"count": 1}}])
    assert [(r.label, r.count) for r in rows] == [("exterior_door", 2), ("exterior_door", 1)]
