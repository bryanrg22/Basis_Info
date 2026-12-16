"""Who decides whether the row planner drafts the outside rows (EVAL_REPORT 162), without a
database: the study's answer where ``process_assets`` passes one (``exterior_on``), else the
``MEASURE_DRAFTS_EXTERIOR`` setting alone, an unset one read as off, so a caller that never
looked at the study (the evaluations, the unit tests) plans the rows it planned before."""

from __future__ import annotations

import pytest

from basis.activities.process_assets import TakeoffPlan
from basis.domain import measure_drafts as md

from .test_missing_inputs import house, room, settings

LABELS = set(md.EXTERIOR_ERROR_PCT)


@pytest.mark.parametrize(
    ("setting", "answer", "on"),
    [
        (None, None, False),  # unset and nobody looked at the study: as before section 162
        (False, None, False),
        (True, None, True),
        (None, True, True),  # the study asked for a gather
        (None, False, False),  # the study never asked
        (False, False, False),
        (True, True, True),
    ],
)
def test_the_studys_answer_decides_else_the_setting_and_unset_is_off(
    setting: bool | None, answer: bool | None, on: bool
) -> None:
    plan = TakeoffPlan.build(
        settings(measure_drafts_exterior=setting),
        house(),
        [room("kitchen")],
        exterior_on=answer,
        exterior_reason="no public records gather has finished yet",
    )
    if on:
        assert set(plan.drafts_not_used) == LABELS
        assert set(plan.drafts_not_used.values()) == {"no public records gather has finished yet"}
    else:
        assert plan.drafts_not_used == {}
    assert plan.draft_settings == {}  # no shell was read, so no draft rule ran
