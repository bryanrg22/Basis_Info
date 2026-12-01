"""A row removed at the assets review (EVAL_REPORT 114): ``apply_corrections`` with a
``component_remove`` at ``assets_review`` leaves the component out of the next revision, so
``process_assets`` builds no asset for it and every other row is as before.

The measured house of ``test_process_assets`` with its exterior rows (two roof rows, siding,
gutter: ``test_measure_drafts_pipeline.add_exterior``). Edges: the removed row is the one that
carried a quantity measured once per property (the other row takes it); a removal beside a
correction of another row; a removal and a correction of the same row (refused, nothing
written); the row stays absent on a later rejection.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import func, select

from basis.activities import Deps
from basis.activities.apply_corrections import ApplyCorrections
from basis.activities.process_assets import ProcessAssets
from basis.db.models import Asset, Component, Takeoff
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.workflow.contracts import ApplyCorrectionsInput, CorrectionInput

from .conftest import Env
from .test_measure_drafts_pipeline import add_exterior, rows_by_label, settings_for
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
REASON = "Furniture: not part of the real property."


def remove(component_id: uuid.UUID, reason: str | None = REASON) -> CorrectionInput:
    return CorrectionInput(
        entity_type="component_remove", entity_id=str(component_id), after={}, reason=reason
    )


async def reject_assets(
    deps: Deps,
    seeded: SeededStudy,
    env: Env,
    corrections: tuple[CorrectionInput, ...],
    *,
    to_revision: int = 2,
) -> None:
    # The workflow gives each call its own activity id; the activity's result is kept by it.
    env.with_info(activity_id=f"apply_corrections:assets_review:r{to_revision - 1}")
    await env.run(
        ApplyCorrections(deps).run,
        ApplyCorrectionsInput(
            study_id=str(seeded.study_id),
            stage="assets_review",
            from_revision=to_revision - 1,
            to_revision=to_revision,
            corrections=corrections,
        ),
    )
    await env.run(
        ProcessAssets(deps).run,
        process(seeded, revision=to_revision, corrections=corrections),
    )


async def first_revision(
    deps: Deps, seeded: SeededStudy, env: Env
) -> tuple[Deps, dict[str, list[tuple[Asset, Takeoff]]]]:
    await seed_extraction(deps, seeded, MEASURED_FIELDS)
    await add_exterior(deps, seeded)
    plain = settings_for(deps)
    await env.run(ProcessAssets(plain).run, process(seeded))
    return plain, await rows_by_label(deps, seeded.study_id, 1)


def quantities(rows: dict[str, list[tuple[Asset, Takeoff]]]) -> dict[str, list[Decimal]]:
    return {label: [t.quantity for _, t in pairs] for label, pairs in sorted(rows.items())}


async def test_a_removed_row_has_no_asset_in_the_next_revision_and_the_rest_is_unchanged(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    plain, before = await first_revision(deps, analyzed, activity_env)
    ((gutter, _),) = before["gutter"]
    assert gutter.component_id is not None
    await reject_assets(plain, analyzed, activity_env, (remove(gutter.component_id),))
    after = await rows_by_label(deps, analyzed.study_id, 2)
    assert "gutter" not in after
    expected = quantities(before)
    del expected["gutter"]
    assert quantities(after) == expected  # every other row: the same quantity
    async with session_scope(deps.sessionmaker) as session:
        carried = await session.scalar(
            select(func.count())
            .select_from(Component)
            .where(Component.study_id == analyzed.study_id, Component.revision == 2)
        )
        first = await session.scalar(
            select(func.count())
            .select_from(Component)
            .where(Component.study_id == analyzed.study_id, Component.revision == 1)
        )
    assert carried == first - 1  # the row is gone from the revision, not hidden
    # ... and stays gone on a later rejection that says nothing about it
    await reject_assets(plain, analyzed, activity_env, (), to_revision=3)
    third = await rows_by_label(deps, analyzed.study_id, 3)
    assert "gutter" not in third
    assert quantities(third) == expected  # revision 3 was built, with every other row


async def test_removing_the_row_that_carried_the_roof_gives_the_roof_to_the_other_row(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    """A quantity measured once per property is on the first row of its kind and 0 on the
    others: removing the carrying row must not remove the roof from the study."""
    plain, before = await first_revision(deps, analyzed, activity_env)
    (carrier, carrier_t), (_, other_t) = before["roof"]
    assert (carrier_t.quantity, other_t.quantity) == (D("2018.36"), D("0.00"))
    assert carrier.component_id is not None
    await reject_assets(plain, analyzed, activity_env, (remove(carrier.component_id),))
    after = await rows_by_label(deps, analyzed.study_id, 2)
    assert [t.quantity for _, t in after["roof"]] == [D("2018.36")]


async def test_a_removal_beside_a_correction_of_another_row_applies_both(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    plain, before = await first_revision(deps, analyzed, activity_env)
    ((gutter, _),) = before["gutter"]
    ((siding, _),) = before["siding"]
    assert gutter.component_id is not None
    typed = CorrectionInput(
        entity_type="asset",
        entity_id=str(siding.id),
        after={"quantity": 2100, "quantity_unit": "SF", "quantity_source": "tape, 2026-11-30"},
    )
    await reject_assets(plain, analyzed, activity_env, (typed, remove(gutter.component_id)))
    after = await rows_by_label(deps, analyzed.study_id, 2)
    assert "gutter" not in after
    assert [t.quantity for _, t in after["siding"]] == [D("2100.00")]


async def test_removing_a_row_and_correcting_its_asset_is_refused_and_nothing_is_written(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    plain, before = await first_revision(deps, analyzed, activity_env)
    ((siding, _),) = before["siding"]
    assert siding.component_id is not None
    typed = CorrectionInput(
        entity_type="asset",
        entity_id=str(siding.id),
        after={"quantity": 2100, "quantity_unit": "SF", "quantity_source": "tape"},
    )
    with pytest.raises(Exception) as caught:  # noqa: PT011 - the code is asserted below
        await reject_assets(plain, analyzed, activity_env, (typed, remove(siding.component_id)))
    assert E.CORRECT_REMOVE_CONFLICT in str(caught.value)
    async with session_scope(deps.sessionmaker) as session:
        written = await session.scalar(
            select(func.count())
            .select_from(Component)
            .where(Component.study_id == analyzed.study_id, Component.revision == 2)
        )
    assert written == 0


async def test_a_removal_without_a_reason_is_refused_by_the_activity_too(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    plain, before = await first_revision(deps, analyzed, activity_env)
    ((gutter, _),) = before["gutter"]
    assert gutter.component_id is not None
    with pytest.raises(Exception) as caught:  # noqa: PT011
        await reject_assets(plain, analyzed, activity_env, (remove(gutter.component_id, None),))
    assert "reason" in str(caught.value)
