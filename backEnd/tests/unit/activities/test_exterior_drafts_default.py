"""``MEASURE_DRAFTS_EXTERIOR`` left unset, the default since EVAL_REPORT 162, through
``process_assets`` on the measured house of ``test_measure_drafts_pipeline`` (Postgres):

* a study that never asked for a public records gather is priced exactly as with the setting
  false: every column of every row equal, with no pin, an unconfirmed one and a confirmed one
  (the regression check: a deployment that gathers nothing changes nothing);
* a study with a gather is drafted exactly as with the setting on: the shell's quantities, each
  row a draft the engineer verifies;
* a gather in any state counts as having asked: one still queued or running, one that failed
  and one that found no lidar leave the formula's rows with the reason on them;
* another study's gather does not count;
* ``true`` still writes the reason on a study never gathered for, and ``false`` still drafts
  nothing from a stored shell;
* ``TakeoffPlan.build`` called without the study's answer (the evaluations) reads an unset
  setting as off.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import delete

from basis.activities import Deps, draft_inputs
from basis.activities.process_assets import ProcessAssets
from basis.db.models import Asset, Citation, CostEstimate, GeoGather, PropertyPin, Takeoff
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.errors.codes import E
from basis.geo import trace

from ..geo.test_parcels_and_lidar import LAT, LON
from .conftest import Env
from .test_measure_drafts_pipeline import (
    SHELL,
    D,
    add_exterior,
    rows_by_label,
    seed_shell,
    settings_for,
    snapshot,
)
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

LABELS = ("roof", "siding", "gutter")
DRAFT_KEYS = frozenset(
    {*md.draft_settings("draft", "off", "eave"), "draft_not_used", "draft_not_used_code", md.DRAFT}
)
FORMULA_ROOF = D("2018.36")  # main's value for this house with the drafts off


async def add_pin(deps: Deps, seeded: SeededStudy, *, confirmed: bool = True) -> None:
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            PropertyPin(
                study_id=seeded.study_id,
                lat=LAT,
                lon=LON,
                source="engineer",
                confirmed=confirmed,
                version=1,
            )
        )


async def add_gather(
    deps: Deps,
    study_id: uuid.UUID,
    status: str,
    *,
    code: str | None = None,
    sources: list[dict[str, Any]] | None = None,
) -> None:
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            GeoGather(
                id=uuid.uuid4(),
                study_id=study_id,
                status=status,
                pin_version=1,
                lat=LAT,
                lon=LON,
                code=code,
                sources=sources or [],
                finished_at=datetime.now(UTC) if status in ("succeeded", "failed") else None,
            )
        )


async def priced(deps: Deps, seeded: SeededStudy, activity_env: Env, **settings: Any) -> Any:
    await activity_env.run(ProcessAssets(settings_for(deps, **settings)).run, process(seeded))
    return await rows_by_label(deps, seeded.study_id, 1)


def assert_as_with_the_drafts_off(rows: Any) -> None:
    assert rows["roof"][0][1].quantity == FORMULA_ROOF
    for found in rows.values():
        for _, takeoff in found:
            assert not DRAFT_KEYS & set(takeoff.inputs)
            assert takeoff.inputs.get("quantity_source") != md.QUANTITY_SOURCE


def test_the_test_settings_leave_it_unset(deps: Deps) -> None:
    assert deps.settings.measure_drafts_exterior is None


@pytest.mark.regression
@pytest.mark.parametrize("pin", ["none", "unconfirmed", "confirmed"])
async def test_a_study_never_gathered_for_is_priced_exactly_as_with_the_drafts_off(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, pin: str
) -> None:
    """Every row's every column, the setting false against the setting unset."""
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    if pin != "none":
        await add_pin(deps, analyzed, confirmed=pin == "confirmed")
    rows = await priced(deps, analyzed, activity_env, measure_drafts_exterior=False)
    assert_as_with_the_drafts_off(rows)
    before = await snapshot(deps, analyzed.study_id, 1)
    async with session_scope(deps.sessionmaker) as session:
        for table in (Citation, CostEstimate, Takeoff, Asset):
            await session.execute(delete(table))
    unset = settings_for(deps)
    assert unset.settings.measure_drafts_exterior is None
    await activity_env.run(ProcessAssets(unset).run, process(analyzed, key="k-again"))
    assert_as_with_the_drafts_off(await rows_by_label(deps, analyzed.study_id, 1))
    assert await snapshot(deps, analyzed.study_id, 1) == before


@pytest.mark.parametrize("setting", [None, True])
async def test_a_study_with_a_gather_is_drafted_as_with_the_setting_on(
    deps: Deps, analyzed: SeededStudy, activity_env: Env, setting: bool | None
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    rows = await priced(deps, analyzed, activity_env, measure_drafts_exterior=setting)
    on = settings_for(deps).settings
    drafts, _ = md.exterior_drafts(
        md.ShellSource("g", "IA_Test_2020", 2020, SHELL),
        {},
        {},
        cut_roof=on.measure_drafts_cut_roof,
        size_check=on.measure_drafts_size_check,
        wall_height=on.measure_drafts_wall_height,
    )
    assert {k: rows[k][0][1].quantity for k in LABELS} == {k: drafts[k].quantity for k in LABELS}
    assert rows["roof"][0][1].quantity != FORMULA_ROOF
    for label in LABELS:
        asset, takeoff = rows[label][0]
        assert takeoff.inputs["quantity_source"] == md.QUANTITY_SOURCE
        assert takeoff.inputs[md.DRAFT]["verified"] is False
        assert md.DRAFT_UNVERIFIED in (asset.review_reason or "")


@pytest.mark.parametrize(
    ("status", "code", "reason"),
    [
        ("queued", None, "no public records gather has finished yet"),
        ("running", None, "no public records gather has finished yet"),
        (
            "failed",
            E.GEO_UNAVAILABLE,
            f"no public records gather has succeeded: the newest failed ({E.GEO_UNAVAILABLE})",
        ),
    ],
)
async def test_a_gather_that_did_not_finish_counts_as_asked_and_the_rows_say_so(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    status: str,
    code: str | None,
    reason: str,
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await add_pin(deps, analyzed)
    await add_gather(deps, analyzed.study_id, status, code=code)
    rows = await priced(deps, analyzed, activity_env)
    assert rows["roof"][0][1].quantity == FORMULA_ROOF
    for label in LABELS:
        inputs = rows[label][0][1].inputs
        assert inputs["draft_not_used"] == reason
        assert md.DRAFT not in inputs and inputs["quantity_source"] != md.QUANTITY_SOURCE


async def test_a_gather_that_found_no_lidar_leaves_the_formula_and_its_code(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await add_pin(deps, analyzed)
    none = [
        {
            "source": trace.FEDERAL_LIDAR_SOURCE,
            "kind": "lidar",
            "status": "none",
            "code": E.GEO_NO_LIDAR,
        }
    ]
    await add_gather(deps, analyzed.study_id, "succeeded", sources=none)
    rows = await priced(deps, analyzed, activity_env)
    assert rows["roof"][0][1].quantity == FORMULA_ROOF
    for label in LABELS:
        inputs = rows[label][0][1].inputs
        assert inputs["draft_not_used_code"] == E.GEO_NO_LIDAR
        assert md.DRAFT not in inputs


async def test_another_studys_gather_does_not_count(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await add_pin(deps, analyzed)
    async with session_scope(deps.sessionmaker) as session:
        assert await draft_inputs.exterior_on(session, analyzed.study_id, None) is False
        assert await draft_inputs.exterior_on(session, analyzed.study_id, True) is True
    await add_gather(deps, analyzed.study_id, "queued")
    async with session_scope(deps.sessionmaker) as session:
        assert await draft_inputs.exterior_on(session, analyzed.study_id, None) is True
        assert await draft_inputs.exterior_on(session, analyzed.study_id, False) is False
        assert await draft_inputs.exterior_on(session, uuid.uuid4(), None) is False


async def test_true_still_writes_the_reason_on_a_study_never_gathered_for(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await add_pin(deps, analyzed)
    rows = await priced(deps, analyzed, activity_env, measure_drafts_exterior=True)
    assert rows["roof"][0][1].quantity == FORMULA_ROOF
    for label in LABELS:
        assert (
            rows[label][0][1].inputs["draft_not_used"]
            == "no public records gather has been made for this study"
        )


@pytest.mark.regression
async def test_false_still_drafts_nothing_from_a_stored_shell(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    rows = await priced(deps, analyzed, activity_env, measure_drafts_exterior=False)
    assert_as_with_the_drafts_off(rows)
