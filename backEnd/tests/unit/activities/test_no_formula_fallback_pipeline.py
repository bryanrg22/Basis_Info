"""No formula stands in for an outside measurement, through ``process_assets`` and the study
result (Postgres; EVAL_REPORT 169, ``MEASURE_FORMULA_FALLBACK``).

The measured house of ``test_process_assets`` (GLA 2,400 SF, two stories) with its exterior
rows (two roof rows, siding, gutter):

* **no lidar asked for** (the default settings): the roof, siding and gutter wait for the
  engineer, unpriced, one blocker per quantity, the report withheld; no row holds a quantity
  from the appraisal's area and stories;
* **the lidar's draft refused**: the same, with the lidar's reason on the row;
* **the lidar drafted it**: the rows are the draft, the same under both settings;
* **the formulas on**: today's rows, priced, as before;
* **the engineer enters the value** (an asset correction's quantity, on either roof row): the
  row is priced on it, the property's roof is counted once, the blocker is gone, and with every
  quantity entered the result carries no blocker the formulas' run does not; each row says
  where its quantity came from.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import delete, select

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.models import Asset, Citation, CostEstimate, Takeoff
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.domain import unmeasured
from basis.domain.money_inputs import MISSING_INPUT
from basis.errors.codes import E
from basis.evidence.result import compute_result, load_schedule
from basis.workflow.contracts import CorrectionInput

from .conftest import Env
from .test_measure_drafts_pipeline import add_exterior, rows_by_label, seed_shell, settings_for
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction, start_revision_two
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
LABELS = ("roof", "siding", "gutter")
WAITING = {f"input:{unmeasured.CODES[label]}" for label in LABELS}
TYPED = {
    "roof": {"quantity": "1950", "quantity_unit": "SF", "quantity_source": "roofer's report"},
    "siding": {"quantity": "2100", "quantity_unit": "SF", "quantity_source": "tape at the site"},
    "gutter": {"quantity": "150", "quantity_unit": "LF", "quantity_source": "tape at the site"},
}


async def run(
    deps: Deps, seeded: SeededStudy, activity_env: Env, key: str | None = None, **settings: Any
) -> Any:
    """Revision 1 priced with ``settings``; ``key`` a new idempotency key for a second run of
    the same revision (the rows deleted first), which the activity would skip otherwise."""
    chosen = {"measure_formula_fallback": False, **settings}  # the product's default
    await activity_env.run(
        ProcessAssets(settings_for(deps, **chosen)).run, process(seeded, key=key)
    )
    return await rows_by_label(deps, seeded.study_id, 1)


async def blockers(deps: Deps, seeded: SeededStudy, revision: int) -> Any:
    async with session_scope(deps.sessionmaker) as session:
        schedule = await load_schedule(session, seeded.study_id, revision)
    return compute_result(schedule, None, revision)


def carrier(rows: Any, label: str) -> Any:
    """The row of the label that carries the property's quantity (the others are measured
    with it)."""
    (found,) = [(a, t) for a, t in rows[label] if "measured_with_asset" not in t.inputs]
    return found


async def priced(deps: Deps, asset: Asset) -> Any:
    async with session_scope(deps.sessionmaker) as session:
        return await session.scalar(select(CostEstimate).where(CostEstimate.asset_id == asset.id))


def assert_no_formula_quantity(rows: Any) -> None:
    """The report never shows a quantity from the appraisal's area and stories on these rows."""
    for label in LABELS:
        for _, t in rows.get(label, []):
            assert t.inputs.get("quantity_source") != "appraisal_derived", (label, t.inputs)
            assert not str(t.formula).startswith("("), t.formula  # the formula's own text


async def test_no_lidar_asked_for_the_rows_wait_and_the_report_is_withheld(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    rows = await run(deps, analyzed, activity_env)
    assert_no_formula_quantity(rows)
    for label in LABELS:
        asset, takeoff = carrier(rows, label)
        assert (
            takeoff.quantity == D("0") and takeoff.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        )
        assert f"input:{unmeasured.CODES[label]}" in (asset.review_reason or "")
        assert takeoff.inputs[unmeasured.SOURCE] == "waiting"
        assert unmeasured.NO_GATHER in takeoff.inputs[unmeasured.SOURCE_TEXT]
        assert await priced(deps, asset) is None or (await priced(deps, asset)).total is None
    (_, first), (_, second) = sorted(
        rows["roof"], key=lambda r: "measured_with_asset" in r[1].inputs
    )
    assert second.quantity == 0 and MISSING_INPUT not in second.inputs
    assert second.inputs[unmeasured.SOURCE] == "with_row"
    result = await blockers(deps, analyzed, 1)
    found = {b.code: b for b in result.blockers}
    assert WAITING <= set(found)
    assert [found[code].assets for code in sorted(WAITING)] == [1, 1, 1]  # once per quantity
    assert found["input:roof_area"].fix == (
        "at the assets review, on the roof row: trace the roof in the measure tool or type its "
        "area (SF)"
    )
    assert result.allocation is None


async def test_a_refused_shell_leaves_the_rows_waiting_with_the_lidars_reason(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed, confirmed=False)
    rows = await run(deps, analyzed, activity_env)
    assert_no_formula_quantity(rows)
    reason = "the pin is not confirmed (nothing is measured before it)"
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        assert takeoff.inputs["draft_not_used"] == reason
        assert takeoff.inputs["draft_not_used_code"] == E.MEASURE_EXTERIOR_NOT_DRAFTED
        assert reason in takeoff.inputs[unmeasured.SOURCE_TEXT]


@pytest.mark.regression
async def test_a_drafted_house_is_the_same_under_both_settings(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    found = []
    for fallback in (False, True):
        rows = await run(
            deps,
            analyzed,
            activity_env,
            key=f"k-fallback-{fallback}",
            measure_formula_fallback=fallback,
            measure_draft_verify_usd=1e9,
        )
        found.append(
            sorted(
                (label, t.quantity, t.unit, t.inputs.get("quantity_source"))
                for label in LABELS
                for _, t in rows[label]
            )
        )
        async with session_scope(deps.sessionmaker) as session:
            for table in (Citation, CostEstimate, Takeoff, Asset):
                await session.execute(delete(table))
    assert found[0] == found[1]
    assert {s for *_, s in found[0]} <= {md.QUANTITY_SOURCE, None}
    assert any(q > 0 for _, q, _, _ in found[0])


@pytest.mark.regression
async def test_with_the_formulas_on_the_rows_are_todays(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    rows = await run(deps, analyzed, activity_env, measure_formula_fallback=True)
    assert carrier(rows, "roof")[1].quantity == D("2018.36")  # main's value (test_process_assets)
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs["quantity_source"] == "appraisal_derived"
        assert MISSING_INPUT not in takeoff.inputs and unmeasured.SOURCE not in takeoff.inputs
    codes = {b.code for b in (await blockers(deps, analyzed, 1)).blockers}
    assert not WAITING & codes


@pytest.mark.parametrize("which", ["carrier", "second"])
async def test_the_engineers_quantities_price_the_rows_and_release_the_report(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, which: str
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    # The formulas' run first: the blockers this house has without the rule.
    await run(deps, analyzed, activity_env, measure_formula_fallback=True)
    baseline = {b.code for b in (await blockers(deps, analyzed, 1)).blockers}
    async with session_scope(deps.sessionmaker) as session:
        for table in (Citation, CostEstimate, Takeoff, Asset):
            await session.execute(delete(table))
    rows = await run(deps, analyzed, activity_env, key="k-no-formula")
    assert WAITING <= {b.code for b in (await blockers(deps, analyzed, 1)).blockers}
    corrections = []
    for label in LABELS:
        target = carrier(rows, label)[0]
        if label == "roof" and which == "second":
            target = next(a for a, t in rows["roof"] if "measured_with_asset" in t.inputs)
        corrections.append(
            CorrectionInput(entity_type="asset", entity_id=str(target.id), after=TYPED[label])
        )
    await start_revision_two(deps, analyzed, activity_env)
    await activity_env.run(
        ProcessAssets(settings_for(deps, measure_formula_fallback=False)).run,
        process(analyzed, revision=2, corrections=tuple(corrections)),
    )
    after = await rows_by_label(deps, analyzed.study_id, 2)
    assert_no_formula_quantity(after)
    for label in LABELS:
        asset, takeoff = carrier(after, label)
        typed = TYPED[label]
        assert (str(takeoff.quantity), takeoff.unit) == (
            f"{typed['quantity']}.00",
            typed["quantity_unit"],
        )
        assert (
            MISSING_INPUT not in takeoff.inputs and takeoff.inputs["quantity_source"] == "engineer"
        )
        assert takeoff.inputs[unmeasured.SOURCE] == "engineer"
        assert takeoff.inputs[unmeasured.SOURCE_TEXT] == (
            f"no measurement: entered by the engineer ({typed['quantity_source']})"
        )
        assert "input:" not in (asset.review_reason or "")
    # The property's roof once: the engineer's 1,950 SF and a $0 row, never twice.
    assert sorted(t.quantity for _, t in after["roof"]) == [D("0"), D("1950.00")]
    (_, with_row) = next((a, t) for a, t in after["roof"] if "measured_with_asset" in t.inputs)
    assert with_row.inputs["quantity_source"] == "engineer"  # the report counts it so
    roof_cost = await priced(deps, carrier(after, "roof")[0])
    assert roof_cost is not None and roof_cost.total is not None and roof_cost.total > 0
    result = await blockers(deps, analyzed, 2)
    codes = {b.code for b in result.blockers}
    assert not WAITING & codes
    assert codes <= baseline  # nothing the formulas' run did not have
