"""An engineer's asset correction stands until changed (EVAL_REPORT 114;
``basis.activities.standing_corrections``).

Found on live run 8: eleven drafts verified in revision 2 were unverified again in revision 3,
because a later rejection rebuilt every row from the start. The measured house of
``test_measure_drafts_pipeline`` (a drafted roof held at a $1 threshold):

* a draft verified in revision 2 is still verified in revision 3, 4 and 5 after rejections that
  say nothing about it, and the report's blocker stays cleared;
* a typed quantity and a class stand the same way; a new correction of the row adds to or
  replaces them (a traced shape replaces a typed quantity and the reverse);
* ``{"reset": true}`` gives the row back to Basis's own values, alone and true only;
* a row removed from the study leaves nothing standing; a correction of one row never moves to
  another;
* ``CORRECTIONS_STAND`` off: the correction applies to one revision, as before;
* the timeline names the engineer whose correction stands, in every later revision
  (``entity.corrected`` ``actor_id`` and ``detail.standing_from_revision``; EVAL_REPORT 166:
  56 such events on a live study had no user).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import select

from basis.activities import Deps
from basis.activities.apply_corrections import ApplyCorrections
from basis.activities.carry_revision import CarryRevision
from basis.activities.corrections import check_asset
from basis.activities.process_assets import ProcessAssets
from basis.db.enums import Bucket, ClassificationMethod
from basis.db.models import Asset, Correction, StudyEvent, Takeoff
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.evidence.result import compute_result, load_schedule
from basis.workflow.contracts import ApplyCorrectionsInput, CarryRevisionInput, CorrectionInput

from .conftest import Env
from .test_measure_drafts_pipeline import (
    add_exterior,
    rows_by_label,
    seed_shell,
    settings_for,
    verified,
)
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
Rows = dict[str, list[tuple[Asset, Takeoff]]]


class Study:
    """The drafted house and its revisions, each built by an assets rejection."""

    def __init__(self, deps: Deps, seeded: SeededStudy, env: Env, **settings: Any) -> None:
        self.base, self.seeded, self.env = deps, seeded, env
        self.deps = settings_for(
            deps, measure_drafts_exterior=True, measure_draft_verify_usd=1.0, **settings
        )
        self.revision = 1

    async def first(self) -> Rows:
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        await add_exterior(self.base, self.seeded)
        await seed_shell(self.base, self.seeded)
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()

    async def rows(self) -> Rows:
        return await rows_by_label(self.base, self.seeded.study_id, self.revision)

    async def reject(self, *corrections: CorrectionInput) -> Rows:
        """An assets rejection with ``corrections``: the next revision's rows."""
        # The workflow gives each call its own activity id; the activity's result is kept by it.
        self.env.with_info(activity_id=f"apply_corrections:assets_review:r{self.revision}")
        await self.env.run(
            ApplyCorrections(self.deps).run,
            ApplyCorrectionsInput(
                study_id=str(self.seeded.study_id),
                stage="assets_review",
                from_revision=self.revision,
                to_revision=self.revision + 1,
                corrections=corrections,
            ),
        )
        self.revision += 1
        await self.env.run(
            ProcessAssets(self.deps).run,
            process(self.seeded, revision=self.revision, corrections=corrections),
        )
        return await self.rows()

    async def blockers(self) -> list[str]:
        async with session_scope(self.base.sessionmaker) as session:
            schedule = await load_schedule(session, self.seeded.study_id, self.revision)
        return [b.code for b in compute_result(schedule, None, self.revision).blockers]


def correct(asset: Asset, after: dict[str, Any], reason: str | None = None) -> CorrectionInput:
    return CorrectionInput(entity_type="asset", entity_id=str(asset.id), after=after, reason=reason)


def verified_shape(takeoff: Takeoff) -> dict[str, Any]:
    """The correction that verifies the row's draft as drawn (the tool's Verified)."""
    return verified(takeoff.inputs[traced.MEASUREMENT])


def typed(quantity: float, unit: str = "SF") -> dict[str, Any]:
    return {"quantity": quantity, "quantity_unit": unit, "quantity_source": "tape, 2026-11-30"}


async def test_a_draft_verified_once_stays_verified_through_later_rejections(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    """The live bug: verify the roof (revision 2), then reject for something else."""
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    roof, roof_t = rows["roof"][0]
    ((siding, _),) = rows["siding"]
    assert md.BLOCKER in await study.blockers()
    drafted = roof_t.quantity
    rows = await study.reject(correct(roof, verified(roof_t.inputs[traced.MEASUREMENT])))
    assert md.BLOCKER not in await study.blockers()
    for other in (correct(siding, typed(2100)), None, None):  # revisions 3, 4 and 5
        siding_now = rows["siding"][0][0]
        rows = await (study.reject(correct(siding_now, other.after)) if other else study.reject())
        _, now = rows["roof"][0]
        assert now.quantity == drafted
        assert now.inputs[md.DRAFT]["verified"] is True, f"revision {study.revision}"
        assert now.inputs[traced.MEASUREMENT]["verified"] is True
        assert md.BLOCKER not in await study.blockers(), f"revision {study.revision}"
    assert study.revision == 5
    assert [t.quantity for _, t in rows["siding"]] == [D("2100.00")]  # and the siding's stood too


async def test_a_typed_quantity_and_a_class_stand_and_a_new_correction_adds_to_them(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    rows = await study.reject(correct(gutter, typed(120, "LF")))
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.method) == (D("120.00"), ClassificationMethod.MANUAL)
    # revision 3: a class on the same row; the quantity is not sent again
    rows = await study.reject(
        correct(gutter, {"bucket": "y15", "recovery_period": "15", "irs_section": "1250"})
    )
    ((gutter, gutter_t),) = rows["gutter"]
    assert gutter_t.quantity == D("120.00")
    assert (gutter.bucket, gutter.method) == (Bucket.Y15, ClassificationMethod.MANUAL)
    # revision 4: nothing about it; both stand
    rows = await study.reject()
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.bucket) == (D("120.00"), Bucket.Y15)
    # revision 5: a new quantity replaces the standing one; the class stays
    rows = await study.reject(correct(gutter, typed(96, "LF")))
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.bucket) == (D("96.00"), Bucket.Y15)


async def test_a_traced_shape_replaces_a_standing_typed_quantity_and_the_reverse(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    roof, roof_t = rows["roof"][0]
    shape = verified(roof_t.inputs[traced.MEASUREMENT])
    drafted = roof_t.quantity
    rows = await study.reject(correct(roof, typed(2500)))
    assert rows["roof"][0][1].quantity == D("2500.00")
    rows = await study.reject(correct(rows["roof"][0][0], shape))  # the shape, not both
    roof, roof_t = rows["roof"][0]
    assert roof_t.quantity == drafted and traced.MEASUREMENT in roof_t.inputs
    rows = await study.reject()  # the shape stands
    assert rows["roof"][0][1].quantity == drafted
    rows = await study.reject(correct(rows["roof"][0][0], typed(2400)))  # typed replaces it
    rows = await study.reject()
    assert rows["roof"][0][1].quantity == D("2400.00")
    assert [t.quantity for _, t in rows["roof"]][1:] == [D("0.00")]  # still measured once


async def test_reset_gives_the_row_back_to_basis(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    roof, roof_t = rows["roof"][0]
    drafted = roof_t.quantity
    rows = await study.reject(correct(roof, typed(2500)))
    rows = await study.reject()
    assert rows["roof"][0][1].quantity == D("2500.00")
    rows = await study.reject(correct(rows["roof"][0][0], {"reset": True}))
    roof, roof_t = rows["roof"][0]
    assert roof_t.quantity == drafted  # Basis's draft again, pending
    assert roof_t.inputs[md.DRAFT]["verified"] is False
    assert roof.method is not ClassificationMethod.MANUAL
    assert md.BLOCKER in await study.blockers()
    rows = await study.reject()  # and nothing comes back
    assert rows["roof"][0][1].quantity == drafted


@pytest.mark.parametrize(
    "after",
    [
        {"reset": False},
        {"reset": "true"},
        {"reset": 1},
        {"reset": True, "bucket": "y5"},
        {"reset": True, "quantity": 5, "quantity_unit": "SF", "quantity_source": "x"},
    ],
)
def test_reset_goes_alone_and_is_true(after: dict[str, Any]) -> None:
    with pytest.raises(Exception, match="reset goes alone"):
        check_asset(after)
    check_asset({"reset": True})


async def test_a_removed_row_leaves_nothing_standing_and_the_rest_is_untouched(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    ((siding, siding_t),) = rows["siding"]
    rows = await study.reject(correct(gutter, typed(120, "LF")))
    ((gutter, _),) = rows["gutter"]
    assert gutter.component_id is not None
    removal = CorrectionInput(
        entity_type="component_remove",
        entity_id=str(gutter.component_id),
        after={},
        reason="Not part of the study.",
    )
    rows = await study.reject(removal)
    assert "gutter" not in rows
    rows = await study.reject()
    assert "gutter" not in rows
    assert [t.quantity for _, t in rows["siding"]] == [siding_t.quantity]  # never corrected


async def test_with_the_setting_off_a_correction_applies_to_one_revision(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env, corrections_stand=False)
    rows = await study.first()
    roof, roof_t = rows["roof"][0]
    drafted = roof_t.quantity
    rows = await study.reject(correct(roof, typed(2500)))
    assert rows["roof"][0][1].quantity == D("2500.00")
    rows = await study.reject()
    assert rows["roof"][0][1].quantity == drafted  # forgotten, as before the setting


# ------------------------------------------------- edges: other gates, hops, concealed rows


async def components_rejection(study: Study) -> None:
    """A rejection at the components gate: the next revision's components are copies (each
    with ``carried_from``) and no assets are built until the gate is approved."""
    study.env.with_info(activity_id=f"apply_corrections:components_review:r{study.revision}")
    await study.env.run(
        ApplyCorrections(study.deps).run,
        ApplyCorrectionsInput(
            study_id=str(study.seeded.study_id),
            stage="components_review",
            from_revision=study.revision,
            to_revision=study.revision + 1,
            corrections=(),
        ),
    )
    study.revision += 1


async def build(study: Study) -> Rows:
    await study.env.run(
        ProcessAssets(study.deps).run, process(study.seeded, revision=study.revision)
    )
    return await study.rows()


async def test_a_rejection_at_the_components_gate_keeps_the_correction(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    roof, roof_t = rows["roof"][0]
    await study.reject(correct(gutter, typed(120, "LF")), correct(roof, verified_shape(roof_t)))
    assert md.BLOCKER not in await study.blockers()
    # Back to the components gate, approved there with no change: the rows are new copies.
    await components_rejection(study)
    rows = await build(study)
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.method) == (D("120.00"), ClassificationMethod.MANUAL)
    assert rows["roof"][0][1].inputs[md.DRAFT]["verified"] is True
    assert md.BLOCKER not in await study.blockers()


async def test_a_correction_is_found_across_revisions_that_built_no_assets(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    await study.reject(correct(gutter, typed(120, "LF")))  # revision 2 has the correction
    # Two rejections at the components gate in a row: revision 3 never builds assets, so
    # revision 4 reads revision 2's rows and follows the component two copies back.
    await components_rejection(study)
    await components_rejection(study)
    assert study.revision == 4
    rows = await build(study)
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.method) == (D("120.00"), ClassificationMethod.MANUAL)
    rows = await study.reject()  # and it is carried on from there
    assert rows["gutter"][0][1].quantity == D("120.00")


async def test_a_reset_of_a_row_nobody_corrected_changes_nothing(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    before = {label: [t.quantity for _, t in found] for label, found in rows.items()}
    ((gutter, _),) = rows["gutter"]
    rows = await study.reject(correct(gutter, {"reset": True}))
    assert {label: [t.quantity for _, t in found] for label, found in rows.items()} == before
    assert rows["gutter"][0][0].method is not ClassificationMethod.MANUAL
    assert "asset_correction" not in rows["gutter"][0][1].inputs


async def test_a_correction_of_one_row_never_moves_to_another_row_of_the_label(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    assert len(rows["roof"]) >= 2  # the roof is seen in two rooms, measured once
    carrier, other = rows["roof"][0][0], rows["roof"][1][0]
    await study.reject(correct(carrier, {"category": "Roof, the engineer's name"}))
    rows = await study.reject()
    by_component = {a.component_id: a for a, _ in rows["roof"]}
    names = {a.category for a in by_component.values()}
    assert "Roof, the engineer's name" in names and len(names) == 2
    corrected = [t for _, t in rows["roof"] if "asset_correction" in t.inputs]
    assert len(corrected) == 1 and other.category in names


async def test_a_concealed_rows_correction_stands_by_its_label_and_resets(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    await study.first()

    async def concealed() -> dict[str, Asset]:
        async with session_scope(deps.sessionmaker) as session:
            found = (
                await session.execute(
                    select(Asset, Takeoff)
                    .join(Takeoff, Takeoff.asset_id == Asset.id)
                    .where(
                        Asset.study_id == analyzed.study_id,
                        Asset.revision == study.revision,
                        Asset.component_id.is_(None),
                    )
                )
            ).all()
        return {takeoff.inputs["label"]: asset for asset, takeoff in found}

    rows = await concealed()
    assert rows, "the measured house has rows of the building model"
    label = "access_control" if "access_control" in rows else sorted(rows)[0]
    was = rows[label].bucket
    after = {"bucket": "y5", "recovery_period": "5", "irs_section": "1245"}
    await study.reject(correct(rows[label], after))
    assert (await concealed())[label].bucket is Bucket.Y5
    await study.reject()  # a later rejection says nothing about it
    row = (await concealed())[label]
    assert (row.bucket, row.method) == (Bucket.Y5, ClassificationMethod.MANUAL)
    await components_rejection(study)  # a concealed row has no component to follow: its label
    await build(study)
    assert (await concealed())[label].bucket is Bucket.Y5
    await study.reject(correct((await concealed())[label], {"reset": True}))
    row = (await concealed())[label]
    assert row.bucket is was and row.method is not ClassificationMethod.MANUAL


@pytest.mark.parametrize("which", [0, 1], ids=["the row that carried it", "its sibling"])
async def test_a_typed_quantity_on_rows_that_share_one_measurement_is_never_counted_twice(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
    which: int,
) -> None:
    """The floor of a room seen in two photos is two rows and one measurement: one row carries
    the quantity and the other is 0. Which row carries it is not fixed from revision to revision
    (live run 8: the carrier moved on four items between revisions 8 and 9, the totals the
    same), so the engineer's figure must stay the only one whichever row it was typed on."""
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    assert sorted(t.quantity for _, t in rows["flooring"])[0] == D("0.00")
    rows = await study.reject(correct(rows["flooring"][which][0], typed(300)))
    for _ in range(4):
        quantities = sorted(t.quantity for _, t in rows["flooring"])
        assert quantities == [D("0.00"), D("300.00")]
        assert sum("asset_correction" in t.inputs for _, t in rows["flooring"]) == 1
        rows = await study.reject()


# ------------------------------------------------ a restore of an older revision (EVAL_REPORT 120)


async def restore(study: Study, revision: int) -> Rows:
    """Restore ``revision`` through the components gate (the API's restore of a revision that
    stopped there): the new revision's components are copies of that revision's, not of the
    latest one's, and the assets are built again."""
    new = study.revision + 1
    await study.env.run(
        CarryRevision(study.deps).run,
        CarryRevisionInput(
            study_id=str(study.seeded.study_id),
            from_revision=revision,
            to_revision=new,
            through="components_review",
            reason="restore",
            idempotency_key=f"restore:r{revision}:to{new}",
        ),
    )
    study.revision = new
    return await build(study)


async def test_a_restored_revision_keeps_the_corrections_it_had_and_not_later_ones(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    """The corrections that stand are the ones of the revision the rows descend from. The
    latest revision with assets was read instead: a restore of revision 2 while revision 3
    exists found none of its rows in revision 3 (they are cousins, not ancestors) and every
    correction was lost."""
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    ((siding, siding_t),) = rows["siding"]
    drafted_siding = siding_t.quantity
    rows = await study.reject(correct(gutter, typed(120, "LF")))  # revision 2
    rows = await study.reject(correct(rows["siding"][0][0], typed(900)))  # revision 3
    assert rows["siding"][0][1].quantity == D("900.00")
    assert rows["gutter"][0][1].quantity == D("120.00")
    rows = await restore(study, 2)  # revision 4 from revision 2
    assert study.revision == 4
    ((gutter, gutter_t),) = rows["gutter"]
    assert (gutter_t.quantity, gutter.method) == (D("120.00"), ClassificationMethod.MANUAL)
    # Revision 3's correction was made after the revision restored: it does not come back.
    assert rows["siding"][0][1].quantity == drafted_siding
    assert "asset_correction" not in rows["siding"][0][1].inputs
    rows = await study.reject()  # and revision 5 follows revision 4
    assert rows["gutter"][0][1].quantity == D("120.00")
    assert rows["siding"][0][1].quantity == drafted_siding


async def test_a_restore_of_a_revision_with_no_assets_reaches_the_one_before_it(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    await study.reject(correct(gutter, typed(120, "LF")))  # revision 2, with assets
    await components_rejection(study)  # revision 3: components only, never built
    await components_rejection(study)  # revision 4
    rows = await build(study)  # revision 4 has assets, the gutter at 120
    rows = await study.reject(correct(rows["gutter"][0][0], typed(96, "LF")))  # revision 5
    assert rows["gutter"][0][1].quantity == D("96.00")
    rows = await restore(study, 3)  # revision 6 from revision 3, which descends from 2
    assert study.revision == 6
    assert rows["gutter"][0][1].quantity == D("120.00")  # revision 2's, not revision 5's 96


async def test_a_standing_correction_names_the_engineer_who_made_it_in_every_revision(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,  # noqa: F811
) -> None:
    """The correction rows are the API's (``POST .../decisions``): one for the gutter's class in
    revision 1, by the owner. Revisions 3 and 4 rebuild the row from it with no correction of
    their own; their ``entity.corrected`` events name the owner and the revision it was sent
    for, and the event of revision 2 (the rejection's own) has no ``standing_from_revision``."""
    study = Study(deps, analyzed, activity_env)
    rows = await study.first()
    ((gutter, _),) = rows["gutter"]
    after = {"bucket": "y15", "recovery_period": "15", "irs_section": "1250"}
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            Correction(
                study_id=analyzed.study_id,
                entity_type="asset",
                entity_id=gutter.id,
                revision=1,
                after=after,
                reason="gutters are land improvements here",
                reviewer_id=analyzed.owner_id,
            )
        )
    await study.reject(correct(gutter, after))
    await study.reject()
    await study.reject()
    async with session_scope(deps.sessionmaker) as session:
        events = (
            await session.scalars(
                select(StudyEvent)
                .where(
                    StudyEvent.study_id == analyzed.study_id,
                    StudyEvent.event_type == "entity.corrected",
                )
                .order_by(StudyEvent.seq)
            )
        ).all()
    assert [e.revision for e in events] == [2, 3, 4]
    assert all(e.actor_type == "engineer" and e.actor_id == analyzed.owner_id for e in events)
    assert [e.detail.get("standing_from_revision") for e in events] == [None, 1, 1]
    assert all(e.detail["reasons"] == ["gutters are land improvements here"] for e in events)
