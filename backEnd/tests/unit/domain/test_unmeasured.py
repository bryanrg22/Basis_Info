"""No formula stands in for an outside measurement (EVAL_REPORT 169, ``MEASURE_FORMULA_FALLBACK``).

The takeoff plan and the row builder of ``process_assets`` without a database:

* with the setting off (the default) the roof, siding, gutter and landscaping rows no measurement
  sizes wait for the engineer, unpriced, with ``input:<code>`` and no formula quantity: with no
  lidar asked for, with the lidar's draft refused, and whatever the appraisal prints or lacks;
* the quantity is the property's: the first row of a label waits, the others are measured with
  it (no blocker of their own);
* a row a lidar draft sizes is the same draft under both settings;
* with the setting on every row is today's formula, as before;
* the engineer's typed quantity prices the waiting row and lifts its missing input;
* every one of these rows says where its quantity came from (:func:`unmeasured.source_of`).
"""

from __future__ import annotations

import copy
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fixtures import fixture_path

from basis.activities.process_assets import (
    TakeoffPlan,
    _cost,
    _measure_source,
    _takeoff,
    _Written,
    measured_by_engineer,
)
from basis.config import Settings
from basis.db.models import Component, Room
from basis.domain import measure_drafts as md
from basis.domain import unmeasured
from basis.domain.cost_table import load_cost_table
from basis.domain.measurements import BuildingMeasurements, Reading, property_quantities
from basis.domain.money_inputs import INPUTS, MISSING_INPUT, codes_in, row_blockers
from basis.geo import shell

from ..geo.test_shell import cloud, derive

D = Decimal
STUDY = uuid.uuid4()
LABELS = ("roof", "siding", "gutter", "landscaping")
SHELL = shell.as_record(derive(cloud(), overhang_m=0.5))
TABLE = load_cost_table(str(fixture_path("cost_table.json")))  # has a roof row (per SF)


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, basis_env="test", **kw)  # type: ignore[call-arg]


def reading(value: str, key: str = "field") -> Reading:
    return Reading(D(value), key, "test")


def house(**kw: Reading | None) -> BuildingMeasurements:
    values: dict[str, Reading | None] = {
        "gla_sf": reading("1800", "improvements.gla_sqft"),
        "stories": reading("2", "improvements.stories"),
        "site_sf": reading("8000", "site.area_sqft"),
    }
    values.update(kw)
    return BuildingMeasurements(**values)  # type: ignore[arg-type]


def room(room_type: str = "exterior") -> Room:
    return Room(id=uuid.uuid4(), study_id=STUDY, room_type=room_type, floor="1", name=room_type)


def component(label: str, at: Room | None) -> Component:
    return Component(
        id=uuid.uuid4(),
        study_id=STUDY,
        room_id=None if at is None else at.id,
        label=label,
        raw={"count": 1},
    )


def source(record: dict[str, Any] | None = None) -> md.ShellSource:
    return md.ShellSource("g-1", "IA_Test_2020", 2020, SHELL if record is None else record)


def plan(m: BuildingMeasurements | None = None, rooms: list[Room] | None = None, **kw: Any) -> Any:
    shell_source = kw.pop("shell", None)
    reason = kw.pop("reason", None)
    on = kw.pop("exterior_on", shell_source is not None or reason is not None)
    return TakeoffPlan.build(
        settings(**kw),
        house() if m is None else m,
        rooms or [],
        exterior_on=on,
        exterior=shell_source,
        exterior_reason=reason,
    )


def take(label: str, p: Any, at: Room | None = None, measured: dict[Any, Any] | None = None) -> Any:
    where = at or room()
    return _takeoff(
        component(label, where), where, None, p, {} if measured is None else measured, uuid.uuid4()
    )


# ------------------------------------------------------------------ the codes


def test_each_outside_quantity_has_its_own_code_and_fix() -> None:
    assert unmeasured.CODES == {
        "roof": "roof_area",
        "siding": "siding_area",
        "gutter": "gutter_length",
        "landscaping": "landscaping_area",
    }
    # The units today's formulas and the lidar drafts write (a gutter is a length).
    assert {k: u for k, (u, _) in unmeasured.UNITS.items()} == {
        "roof": "SF",
        "siding": "SF",
        "gutter": "LF",
        "landscaping": "SF",
    }
    for label, code in unmeasured.CODES.items():
        found = INPUTS[code]
        assert found.reason == f"input:{code}"
        assert f"on the {label} row" in found.fix and "measure tool" in found.fix
        assert "not measured" in found.what and "does not estimate it" in found.what


def test_the_blockers_count_one_per_quantity() -> None:
    reasons = "rule:x; input:roof_area; input:siding_area"
    assert codes_in(reasons) == ["roof_area", "siding_area"]
    blockers = row_blockers(["roof_area", "gutter_length", "roof_area"])
    assert [(b.code, b.assets) for b in blockers] == [
        ("input:roof_area", 2),
        ("input:gutter_length", 1),
    ]


def test_a_waiting_row_records_no_quantity_and_no_formula_number() -> None:
    for label in LABELS:
        t = unmeasured.waiting(label, 1, "no lidar draft")
        unit, method = unmeasured.UNITS[label]
        assert (t.quantity, t.unit, t.method) == (D("0.00"), unit, method)
        assert t.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        assert t.formula.startswith("not measured: ")
        assert not any(c.isdigit() for c in t.formula)
        assert "quantity_source" not in t.inputs
        assert t.inputs[unmeasured.SOURCE] == "waiting"
        assert "no lidar draft" in str(t.inputs[unmeasured.SOURCE_TEXT])


# ------------------------------------------------------------------ the plan


def test_the_default_is_no_formula() -> None:
    assert settings().measure_formula_fallback is False
    p = plan()
    for label in LABELS:
        assert label not in p.property
        assert p.property_missing[label] == unmeasured.CODES[label]


@pytest.mark.parametrize(
    "m",
    [
        house(),
        house(stories=None),
        house(site_sf=None),
        BuildingMeasurements(),
        None,
    ],
    ids=["full", "no-stories", "no-site", "no-gla", "no-fields"],
)
def test_the_row_waits_for_the_measurement_whatever_the_appraisal_prints(m: Any) -> None:
    """With the GLA or the stories missing too, what the row needs is still the measurement:
    fixing the appraisal would not size it any more."""
    p = TakeoffPlan.build(settings(), m, [room()])
    for label in LABELS:
        t = take(label, p)
        assert t.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        assert t.quantity == D("0.00")


def test_typical_areas_by_setting_do_not_bring_the_formula_back() -> None:
    p = plan(takeoff_areas="typical")
    assert take("roof", p).inputs[MISSING_INPUT] == "roof_area"


@pytest.mark.regression
def test_with_the_formulas_on_every_row_is_todays() -> None:
    p = plan(measure_formula_fallback=True)
    expected = property_quantities(house())
    for label in LABELS:
        t = take(label, p)
        assert t.quantity == expected[label].quantity and t.formula == expected[label].formula
        assert t.inputs["quantity_source"] == "appraisal_derived"
        assert MISSING_INPUT not in t.inputs and unmeasured.SOURCE not in t.inputs


def test_a_sketch_patio_is_not_one_of_these_rows() -> None:
    assert "patio" not in unmeasured.CODES


# ------------------------------------------------------------------ the rows


def test_no_lidar_asked_for_the_rows_say_so() -> None:
    p = plan()
    roof = take("roof", p)
    assert unmeasured.NO_GATHER in str(roof.inputs[unmeasured.SOURCE_TEXT])
    assert "draft_not_used" not in roof.inputs  # section 162: nobody asked, no lidar reason
    lawn = take("landscaping", p)
    assert unmeasured.NOTHING_MEASURES_IT in str(lawn.inputs[unmeasured.SOURCE_TEXT])


def test_a_refused_shell_leaves_the_rows_waiting_with_the_lidars_reason() -> None:
    record = copy.deepcopy(SHELL)
    record["code"] = "BASIS-GEO-018"
    record["refusals"] = [{"part": "building", "code": "BASIS-GEO-018"}]
    p = plan(shell=source(record))
    for label in ("roof", "siding", "gutter"):
        t = take(label, p)
        assert t.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        assert t.inputs["draft_not_used"] == "the shell was refused (BASIS-GEO-018)"
        assert "the shell was refused (BASIS-GEO-018)" in str(t.inputs[unmeasured.SOURCE_TEXT])
        assert "replaced_formula" not in t.inputs and "replaced_quantity" not in t.inputs


def test_no_shell_with_the_drafts_on_says_why() -> None:
    p = plan(reason="no public records gather has finished yet")
    t = take("gutter", p)
    assert t.inputs[MISSING_INPUT] == "gutter_length"
    assert "no public records gather has finished yet" in str(t.inputs[unmeasured.SOURCE_TEXT])


@pytest.mark.regression
def test_a_drafted_row_is_the_same_draft_under_both_settings() -> None:
    off = plan(shell=source())
    on = plan(shell=source(), measure_formula_fallback=True)
    assert set(off.drafts) == {"roof", "siding", "gutter"} == set(on.drafts)
    for label in off.drafts:
        a, b = take(label, off), take(label, on)
        assert (a.quantity, a.unit, a.formula, a.inputs) == (
            b.quantity,
            b.unit,
            b.formula,
            b.inputs,
        )
    # The lawn is not drafted: it waits with the setting off, and is today's with it on.
    assert take("landscaping", off).inputs[MISSING_INPUT] == "landscaping_area"
    assert take("landscaping", on).inputs["quantity_source"] == "appraisal_derived"


def test_one_part_refused_drafts_the_rest_and_the_refused_part_waits() -> None:
    record = copy.deepcopy(SHELL)
    del record["roof_outline"]
    p = plan(shell=source(record))
    assert take("roof", p).inputs[MISSING_INPUT] == "roof_area"
    assert take("siding", p).inputs["quantity_source"] == md.QUANTITY_SOURCE


def test_the_quantity_is_measured_once_for_the_property() -> None:
    p = plan()
    measured: dict[Any, Any] = {}
    at = room()
    first = take("roof", p, at, measured)
    second = take("roof", p, room(), measured)
    assert first.inputs[MISSING_INPUT] == "roof_area"
    assert MISSING_INPUT not in second.inputs  # no blocker of its own
    assert second.quantity == D("0.00") and second.formula.startswith("measured once per property")
    assert isinstance(second.inputs["measured_with_asset"], str)


def test_a_counted_row_and_a_room_row_are_untouched() -> None:
    """Only the four outside quantities: a counted light and a bedroom's carpet are as before."""
    bedroom = room("bedroom")
    off = TakeoffPlan.build(settings(), house(), [bedroom])
    on = TakeoffPlan.build(settings(measure_formula_fallback=True), house(), [bedroom])
    for label in ("light_fixture", "carpet"):
        a, b = take(label, off, bedroom), take(label, on, bedroom)
        assert (a.quantity, a.unit, a.formula, a.inputs) == (
            b.quantity,
            b.unit,
            b.formula,
            b.inputs,
        )


# ------------------------------------------------------------------ the engineer


def test_the_engineers_quantity_prices_the_waiting_row() -> None:
    p = plan()
    waiting = take("roof", p)
    typed = {"quantity": "1900", "quantity_unit": "SF", "quantity_source": "roofer's report"}
    t = measured_by_engineer(waiting, typed)
    assert (t.quantity, t.unit) == (D("1900.00"), "SF") and MISSING_INPUT not in t.inputs
    cost, _, why = _cost(t, p.index, TABLE, "roof")
    assert why is None and cost is not None and cost.total > 0
    kind, text = unmeasured.source_of(t.inputs) or ("", "")
    assert kind == "engineer"
    assert text == "no measurement: entered by the engineer (roofer's report)"
    before, _, held = _cost(waiting, p.index, TABLE, "roof")
    assert before is None and held is not None and held.reason == "input:roof_area"


# ------------------------------------------------------------------ where each came from


def test_source_of_each_kind() -> None:
    lidar = {"drawn_by": md.SHELL_DRAWN_BY, "verified": False}
    assert unmeasured.source_of({md.DRAFT: lidar, "quantity_source": "draft"}) == (
        "lidar_draft",
        "drafted by Basis from the lidar, not verified",
    )
    verified = {**lidar, "verified": True}
    assert unmeasured.source_of(
        {md.DRAFT: verified, "quantity_source": "engineer", "measured_by_engineer": "lidar"}
    ) == ("lidar_draft", "drafted by Basis from the lidar, verified by the engineer (lidar)")
    replaced = {**lidar, "replaced_by": "engineer"}
    assert unmeasured.source_of({md.DRAFT: replaced, "quantity_source": "engineer"}) == (
        "engineer",
        "entered by the engineer in place of Basis's lidar draft",
    )
    assert unmeasured.source_of({"measured_with_asset": "a-1"}) == (
        "with_row",
        "measured once for the property: see asset a-1",
    )
    assert unmeasured.source_of({MISSING_INPUT: "roof_area", unmeasured.SOURCE_TEXT: "w"}) == (
        "waiting",
        "w",
    )
    assert unmeasured.source_of({"quantity_source": "appraisal_derived"}) is None
    assert unmeasured.source_of({MISSING_INPUT: "gla"}) is None


def written(inputs: dict[str, Any]) -> _Written:
    return _Written(None, None, None, None, inputs, None, None, None, {})  # type: ignore[arg-type]


def test_a_row_measured_with_the_waiting_one_takes_its_source() -> None:
    first = uuid.uuid4()
    entered = {"quantity_source": "engineer", unmeasured.SOURCE_TEXT: "no measurement: entered"}
    inputs: dict[str, Any] = {
        "measured_with_asset": str(first),
        unmeasured.SOURCE: "waiting",
        unmeasured.SOURCE_TEXT: "waiting for the engineer",
    }
    _measure_source(inputs, {first: written(entered)})
    assert inputs["quantity_source"] == "engineer"
    assert inputs[unmeasured.SOURCE] == "with_row"
    assert inputs[unmeasured.SOURCE_TEXT] == (
        f"measured once for the property: see asset {first} (no measurement: entered)"
    )
    still = {MISSING_INPUT: "roof_area", unmeasured.SOURCE_TEXT: "waiting for the engineer"}
    inputs = {"measured_with_asset": str(first), unmeasured.SOURCE: "waiting"}
    _measure_source(inputs, {first: written(still)})
    assert "quantity_source" not in inputs and inputs[unmeasured.SOURCE] == "with_row"
