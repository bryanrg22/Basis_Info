"""A firm sees the same history whether or not the developer-only rows exist (EVAL_REPORT 167).

Two studies of one firm get the same rows the way the workers write them before this change:
steps that completed, a step that failed and was retried, a stage move and a gate, a review
decision by the engineer, a gather requested, started and completed. The second study also
gets what this change adds: every attempt's ``activity.started`` row (one of them a killed
attempt with no end), and a gather's and a capture's step rows. Then every route a firm reads
answers the same for both, once ids and times are taken out: the timeline (whole, page by
page, and asked for each developer-only type by name), its steps, the audit, and the user's
own activity. The developers' trace of the second study has every one of the added rows.
Real PostgreSQL; synthetic rows.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from apitest_support import Api
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.audit.study_trace import build_trace
from basis.db.repositories.study_event import OPERATOR_ONLY_EVENTS, StudyEventRepository
from basis.db.repositories.study_trace import StudyTraceRepository, read_only
from basis.db.session import session_scope
from basis.errors.codes import E

pytestmark = pytest.mark.integration

START = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
WORKFLOW = "study-wf"
RUN = "run-1"


async def write(
    sm: async_sessionmaker[AsyncSession], sid: uuid.UUID, user: uuid.UUID, *, added: bool
) -> None:
    """The rows of one run; ``added`` writes this change's rows too, where the workers do."""

    async def event(event_type: str, **fields: Any) -> None:
        async with session_scope(sm) as session:
            await StudyEventRepository(session).record(sid, event_type, **fields)

    def attempt(activity_id: str, number: int) -> dict[str, Any]:
        return {
            "workflow_id": WORKFLOW,
            "run_id": RUN,
            "activity": activity_id.split(":")[0],
            "activity_id": activity_id,
            "attempt": number,
            "started_at": START + timedelta(seconds=number),
            "detail": {"origin": "system"},
        }

    async def step(activity_id: str, number: int, end: str | None, **end_fields: Any) -> None:
        if added:
            await event("activity.started", actor="system", **attempt(activity_id, number))
        if end is not None:
            fields = {**attempt(activity_id, number), "duration_ms": 120, **end_fields}
            await event(end, actor="system", **fields)

    await step("list_photos", 1, "activity.completed")
    await step("ingest_appraisal:r1", 1, "activity.failed", code=E.WF_UNEXPECTED_ERROR)
    await step("ingest_appraisal:r1", 2, "activity.completed")
    if added:
        # A worker killed in this attempt: a start and nothing after it.
        await step("analyze_photo:p1:r1", 1, None)
    await step("analyze_photo:p1:r1", 2, "activity.completed")
    await event("stage.entered", actor="system", stage="appraisal_review", revision=1)
    await event("gate.opened", actor="system", stage="appraisal_review", revision=1)
    await event(
        "review.decided",
        actor="engineer",
        actor_id=user,
        stage="appraisal_review",
        revision=1,
        detail={"decision": "approve"},
    )
    if added:
        # The engineer's own request reaches a developer-only row too: still not theirs to see.
        await event("activity.started", actor="system", actor_id=user, **attempt("transition", 1))
    gather = uuid.uuid4()
    work = {"entity_type": "geo_gather", "entity_id": gather}
    await event("geo.requested", actor="engineer", actor_id=user, **work)
    await event("geo.started", actor="system", **work)
    for prefix in ("geo", "capture") if added else ():
        step_detail = {"step": "imagery", "step_id": f"{prefix}-1", "outcome": "ok"}
        await event(f"{prefix}.step_started", actor="system", **work, detail=step_detail)
        await event(
            f"{prefix}.step_ended", actor="system", **work, duration_ms=5, detail=step_detail
        )
    await event("geo.completed", actor="system", **work, duration_ms=30)


VOLATILE = {"id", "seq", "study_id", "at", "created_at", "request_id", "entity_id", "next_cursor"}


def plain(value: Any, key: str = "") -> Any:
    """``value`` without the members that differ between two studies: ids, cursors, the times
    the database gave the rows, and the stage visits' durations computed from those times."""
    if isinstance(value, dict):
        return {
            k: plain(v, k)
            for k, v in value.items()
            if k not in VOLATILE
            and not (k.endswith("_at") and k != "started_at")
            and not (key == "stages" and k.endswith("_ms"))
        }
    if isinstance(value, list) and key == "stages":
        return [plain(v, key) for v in value]
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


async def body(api: Api, path: str, **params: Any) -> dict[str, Any]:
    response = await api.get("alice", path, params=params)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def pages(api: Api, sid: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": 1} | ({"cursor": cursor} if cursor else {})
        page = await body(api, f"/v1/studies/{sid}/timeline", **params)
        items += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            return items


async def firm_view(api: Api, sid: str) -> dict[str, Any]:
    activity = await body(api, "/v1/me/activity", limit=200)
    return {
        "timeline": (await body(api, f"/v1/studies/{sid}/timeline"))["items"],
        "paged": await pages(api, sid),
        "steps": await body(api, f"/v1/studies/{sid}/timeline/steps"),
        "audit": await body(api, f"/v1/studies/{sid}/audit"),
        "activity": [i for i in activity["items"] if i["study_id"] == sid],
        "by_type": {
            t: (await body(api, f"/v1/studies/{sid}/timeline", event_type=t))["items"]
            for t in sorted(OPERATOR_ONLY_EVENTS)
        },
    }


async def test_a_firm_sees_the_same_history_with_and_without_the_developer_only_rows(
    api: Api, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    # One name for both, so the user's activity (which names the property) can be compared.
    before = await api.create_study("alice", "Twelve Main")
    after = await api.create_study("alice", "Twelve Main")
    user = uuid.UUID(before["created_by"])
    await write(sessionmaker, uuid.UUID(before["id"]), user, added=False)
    await write(sessionmaker, uuid.UUID(after["id"]), user, added=True)

    seen_before = await firm_view(api, before["id"])
    seen_after = await firm_view(api, after["id"])

    assert plain(seen_after) == plain(seen_before)
    # What the comparison is about is there: the run's rows, a retried step, the decision.
    types = [e["event_type"] for e in seen_after["timeline"]]
    assert types.count("activity.completed") == 3 and "activity.failed" in types
    assert "review.decided" in [i["event_type"] for i in seen_after["activity"]]
    assert [s["activity_id"] for s in seen_after["steps"]["steps"]] == [
        "list_photos",
        "ingest_appraisal:r1",
        "analyze_photo:p1:r1",
    ]
    assert seen_after["by_type"] == {t: [] for t in OPERATOR_ONLY_EVENTS}
    assert not OPERATOR_ONLY_EVENTS & set(types)

    # The developers' trace has every added row.
    async with read_only(sessionmaker) as session:
        rows = await StudyTraceRepository(session).load(uuid.UUID(after["id"]))
    assert rows is not None
    written = [e.event_type for e in rows.events]
    assert written.count("activity.started") == 6
    for kind in ("geo.step_started", "geo.step_ended", "capture.step_started"):
        assert kind in written
    # The killed attempt is open on the trace, named by its number (and the start written with
    # the engineer's id, which has no end here either).
    document = build_trace(rows)
    [step_open] = [g for g in document["gaps"] if g["code"] == "step_open"]
    killed, transition = (i["reason"] for i in step_open["items"])
    assert killed.startswith("analyze_photo:p1:r1 attempt 1 was started at ")
    assert killed.endswith("(attempt 2 ended after it)")
    assert transition.startswith("transition attempt 1 was started at ")
