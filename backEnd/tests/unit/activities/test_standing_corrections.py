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
* ``CORRECTIONS_STAND`` off: the correction applies to one revision, as before.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from lifecycletest_support import SeededStudy

from basis.activities import Deps
from basis.activities.apply_corrections import ApplyCorrections
from basis.activities.corrections import check_asset
from basis.activities.process_assets import ProcessAssets
from basis.db.enums import Bucket, ClassificationMethod
from basis.db.models import Asset, Takeoff
from basis.db.session import session_scope
from basis.domain import measure_drafts as md
from basis.domain import traced
from basis.evidence.result import compute_result, load_schedule
from basis.workflow.contracts import ApplyCorrectionsInput, CorrectionInput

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
