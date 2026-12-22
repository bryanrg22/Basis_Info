"""The study's LLM budget: exhausted -> remaining LLM work skipped and flagged, not failed.

BUILD_PLAN 6.3 ``test_budget``: remaining LLM activities are skipped, items are flagged
``needs_review``, and the workflow still reaches review and completes. ``BudgetExceededError``
is non-retryable (one attempt).

The appraisal review does not wait for the photo stage (patch ``appraisal-gate-early-v1``), so
its status says nothing yet about a photo the budget refuses. Both tests hold the photos until
that review is open (:class:`PhotosHeld`), which is the order that failed in CI when the gate's
status was read for the flag, and read the flag once the photo stage has ended.
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
from lifecycle_support import Harness
from sqlalchemy import func, select
from temporalio import activity

from basis.activities.analyze_photo import AnalyzePhoto
from basis.db.models import Asset
from basis.db.session import session_scope
from basis.workflow.contracts import AnalyzePhotoInput, AnalyzePhotoOutput

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

# Every photo here carries an unlisted item ("other") that no rule classifies, so whichever
# two photos the budget covers, process_assets must reserve model budget for a residual
# component (4 iterations x $0.002 = $0.008). Photo order is not guaranteed.
PHOTOS = ["living_1.jpg", "bedroom_1.jpg", "living_2.jpg"]


class PhotosHeld:
    """``analyze_photo`` that waits (heartbeating) until the test opens it, so the appraisal
    review certainly opens while every photo is still waiting to be analyzed."""

    def __init__(self, harness: Harness) -> None:
        self.real = AnalyzePhoto(harness.deps)
        self.open = asyncio.Event()

    @activity.defn(name="analyze_photo")
    async def run(self, input: AnalyzePhotoInput) -> AnalyzePhotoOutput:
        while not self.open.is_set():
            activity.heartbeat("held")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.open.wait(), 1.0)
        return await self.real.run(input)


async def test_budget_exceeded_flags_items_and_the_study_still_completes(
    harness: Harness,
) -> None:
    # 0.025 covers two photos (0.01 each); the third gets 0.005 and the activity refuses it.
    # Assets then need up to 0.008 for the one residual component > 0.005: refused too.
    study = await harness.seed(photos=PHOTOS)
    photos = PhotosHeld(harness)
    async with harness.worker(analyze_photo=photos.run):
        started = await harness.start(study, budget_usd=0.025, photo_concurrency=1)
        handle = started.handle
        # The appraisal review is open and no photo has been analyzed: nothing is flagged yet.
        status = await harness.wait_awaiting(handle, "appraisal_review", 1)
        assert (status.pending_photos, status.flagged_photos) == (len(PHOTOS), ())
        photos.open.set()
        status = await harness.wait_photos(handle, len(PHOTOS))
        [third] = status.flagged_photos
        # The photo is re-analyzed from the components review (patch components-gate-v1).
        assert status.needs_review_stages == ("components_review",)
        assert status.budget_remaining_usd == pytest.approx(0.005)

        await harness.approve(handle, "appraisal_review")
        await harness.approve(handle, "rooms_review")
        await harness.approve(handle, "components_review")
        status = await harness.wait_awaiting(handle, "assets_review", 1)
        assert status.needs_review_stages == ("components_review", "assets_review")
        await harness.approve(handle, "assets_review")
        result = await harness.result(handle)

    assert result.outcome == "completed"
    history = await handle.fetch_history()
    scheduled = {
        e.event_id: e.activity_task_scheduled_event_attributes.activity_id
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
    }
    failed = [
        (
            scheduled[e.activity_task_failed_event_attributes.scheduled_event_id],
            e.activity_task_failed_event_attributes.failure.application_failure_info.type,
        )
        for e in history.events
        if e.HasField("activity_task_failed_event_attributes")
    ]
    assert failed == [
        (f"analyze_photo:{third}:r1", "BudgetExceededError"),
        ("process_assets:r1", "BudgetExceededError"),
    ]
    async with session_scope(harness.sessionmaker) as session:
        assets = await session.scalar(
            select(func.count()).select_from(Asset).where(Asset.study_id == study.study_id)
        )
    assert assets == 0  # refused up front: no partial rows


async def test_exhausted_budget_skips_the_activity_entirely(harness: Harness) -> None:
    study = await harness.seed(photos=PHOTOS)
    photos = PhotosHeld(harness)
    async with harness.worker(analyze_photo=photos.run):
        started = await harness.start(study, budget_usd=0.02, photo_concurrency=1)
        status = await harness.wait_awaiting(started.handle, "appraisal_review", 1)
        assert (status.pending_photos, status.flagged_photos) == (len(PHOTOS), ())
        photos.open.set()
        status = await harness.wait_photos(started.handle, len(PHOTOS))
    [skipped] = status.flagged_photos
    assert status.budget_remaining_usd == pytest.approx(0.0)
    history = await started.handle.fetch_history()
    photo_activities = [
        e.activity_task_scheduled_event_attributes.activity_id
        for e in history.events
        if e.HasField("activity_task_scheduled_event_attributes")
        and e.activity_task_scheduled_event_attributes.activity_type.name == "analyze_photo"
    ]
    assert len(photo_activities) == 2
    assert f"analyze_photo:{skipped}:r1" not in photo_activities  # never scheduled
