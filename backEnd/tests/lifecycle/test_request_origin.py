"""One request id from the API call through the run, its steps, its calls and its log lines
(EVAL_REPORT 166; patch ``request-origin-v1``; docs/api/STUDY_TRACE.md section 10).

The harness starts the workflow the way ``POST .../start`` does (the input names the request and
its user) and sends each decision the way the relay does (``Decision.request_id``). Every step
the start causes carries the start's request, every step a decision causes the decision's, and
a photo analysed in the background for the start keeps the start's after the appraisal is
approved. A retry and a cancellation name their own request. A run no request started says so
(``origin`` ``system``). Each case ends with the study trace: no missing cause on these rows.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from lifecycle_support import REVIEWER_ID, Harness, Started
from sqlalchemy import select
from temporalio import activity
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError

from basis.activities.export_report import ExportReport
from basis.audit.study_trace import build_trace
from basis.db.models import LlmCall, StudyEvent
from basis.db.repositories.study_trace import StudyTraceRepository
from basis.db.session import session_scope
from basis.obs.logging import get_context
from basis.temporal.service import TemporalWorkflowService
from basis.workflow.contracts import ExportReportInput, ExportReportOutput, RetryRequest
from basis.workflow.origin import Origin

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

START = "req-start-0001"
CAUSE_GAPS = {
    "action_without_request_id",
    "event_without_actor",
    "step_without_request_id",
    "call_without_request_id",
    "call_without_user",
    "run_origin_unknown",
}
#: Set to a directory to keep the end-to-end trace the command prints (EVAL_REPORT 166).
E2E_OUT = "BASIS_TRACE_IDS_E2E_OUT"
BACKEND = Path(__file__).resolve().parents[2]


class ContextLog(logging.Handler):
    """Each record of the worker's activity logger with the log context it was written in."""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.lines: list[tuple[str, dict[str, Any]]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append((record.getMessage(), get_context()))


@contextmanager
def activity_log() -> Iterator[ContextLog]:
    handler = ContextLog()
    logger = logging.getLogger("basis.worker.interceptors")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


async def events_of(harness: Harness, study_id: uuid.UUID) -> list[StudyEvent]:
    async with session_scope(harness.sessionmaker) as session:
        rows = await session.scalars(
            select(StudyEvent).where(StudyEvent.study_id == study_id).order_by(StudyEvent.seq)
        )
        return list(rows.all())


async def calls_of(harness: Harness, study_id: uuid.UUID) -> list[LlmCall]:
    async with session_scope(harness.sessionmaker) as session:
        rows = await session.scalars(select(LlmCall).where(LlmCall.study_id == study_id))
        return list(rows.all())


async def trace_of(harness: Harness, study_id: uuid.UUID) -> dict[str, Any]:
    async with session_scope(harness.sessionmaker) as session:
        rows = await StudyTraceRepository(session).load(study_id)
    assert rows is not None
    return build_trace(rows)


def cause_gaps(document: dict[str, Any]) -> dict[str, int]:
    return {g["code"]: g["count"] for g in document["gaps"] if g["code"] in CAUSE_GAPS}


def request(stage: str) -> str:
    return f"req-{stage}"


async def decide(harness: Harness, started: Started, stage: str, revision: int = 1) -> None:
    await harness.wait_awaiting(started.handle, stage, revision)  # type: ignore[arg-type]
    decision = harness.decision(stage, revision).model_copy(  # type: ignore[arg-type]
        update={"request_id": request(stage)}
    )
    await harness.decide(started.handle, decision)


async def approve_everything(harness: Harness, started: Started) -> list[str]:
    """Every gate approved, each decision with its own request id; the gates, in order."""
    gates = ["appraisal_review", "rooms_review"]
    for stage in gates:
        await decide(harness, started, stage)
    status = await harness.wait_for(
        started.handle,
        lambda s: s.awaiting in ("components_review", "assets_review"),
        "the gate after the rooms review",
    )
    if status.awaiting == "components_review":
        gates.append("components_review")
        await decide(harness, started, "components_review", status.revision)
    gates.append("assets_review")
    await decide(harness, started, "assets_review", status.revision)
    return gates


async def keep_the_command_output(harness: Harness, study_id: uuid.UUID) -> None:
    """With ``BASIS_TRACE_IDS_E2E_OUT`` set: run ``python -m basis.audit.study_trace`` on the
    test database and keep its document and console view there (the end-to-end record)."""
    out = os.environ.get(E2E_OUT)
    if not out:
        return
    folder = Path(out)
    folder.mkdir(parents=True, exist_ok=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AZURE_OPENAI_API_KEY")
    }
    env |= {"BASIS_ENV": "test", "DATABASE_URL": str(harness.settings.database_url)}
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "basis.audit.study_trace",
        str(study_id),
        "--every-finding",
        "--out",
        str(folder / "trace.json"),
        cwd=BACKEND,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await process.communicate()
    (folder / "console.txt").write_bytes(output)


async def test_one_request_id_runs_from_the_start_through_every_step_call_and_log_line(
    harness: Harness,
) -> None:
    study = await harness.seed()
    owner = str(study.owner_id)
    with activity_log() as log:
        async with harness.worker():
            started = await harness.start(study, request_id=START, requested_by=owner)
            gates = await approve_everything(harness, started)
            result = await harness.result(started.handle)
    assert result.outcome == "completed"
    asked = {START, *(request(g) for g in gates)}

    events = await events_of(harness, study.study_id)
    [run_started] = [e for e in events if e.event_type == "run.started"]
    assert run_started.request_id == START
    assert run_started.detail["origin"] == "api" and run_started.detail["requested_by"] == owner
    [run_ended] = [e for e in events if e.event_type == "run.ended"]
    assert run_ended.request_id == request("assets_review")  # the last decision ended it

    steps = [e for e in events if e.event_type.startswith("activity.")]
    assert steps and all(e.request_id in asked for e in steps)
    assert all(e.detail["origin"] == "api" for e in steps)
    by_activity: dict[str, set[str | None]] = {}
    for step in steps:
        by_activity.setdefault(step.activity or "", set()).add(step.request_id)
    # The start's steps, and the photos analysed in the background for the start, keep its id
    # after the appraisal is approved; each decision reached at least one step of its own.
    assert by_activity["record_run_start"] == {START}
    assert by_activity["analyze_photo"] == {START}
    assert by_activity["export_report"] == {request("assets_review")}
    assert {e.request_id for e in steps} == asked
    # Every step a decision caused names that decision's reviewer.
    for step in steps:
        expected = owner if step.request_id == START else str(REVIEWER_ID)
        assert step.detail["requested_by"] == expected, step.activity_id

    calls = await calls_of(harness, study.study_id)
    assert calls, "the run made paid calls"
    assert all(c.api_request_id in asked for c in calls)
    assert all(c.org_id == study.org_id for c in calls)
    assert all(c.user_id in (study.owner_id, REVIEWER_ID) for c in calls)
    assert {c.api_request_id for c in calls if c.activity == "analyze_photo"} == {START}
    assert all(e.org_id == study.org_id for e in events)

    # The worker's log lines: every attempt's end line names its request and origin.
    ends = [ctx for message, ctx in log.lines if message.startswith("activity ")]
    assert len(ends) == len(steps)
    assert all(ctx.get("request_id") in asked and ctx.get("origin") == "api" for ctx in ends)

    document = await trace_of(harness, study.study_id)
    assert cause_gaps(document) == {}
    start = next(r for r in document["requests"] if r["request_id"] == START)
    assert start["runs_started"] == [str((await harness.runs(study.study_id))[0].id)]
    assert start["steps"] > 0 and start["calls"] > 0
    assert set(start["user_ids"]) == {owner}
    # A call nested under a step carries that step's request.
    by_seq = {e["seq"]: e for e in document["entries"]}
    nested = [e for e in document["entries"] if e["parent_seq"] is not None]
    assert nested
    assert all(e["request_id"] == by_seq[e["parent_seq"]]["request_id"] for e in nested)
    await keep_the_command_output(harness, study.study_id)


async def test_a_run_no_request_started_says_so_and_is_not_a_gap(harness: Harness) -> None:
    study = await harness.seed()
    async with harness.worker():
        started = await harness.start(study)
        await harness.wait_awaiting(started.handle, "appraisal_review", 1)
        await started.handle.terminate("the test is done")
    events = await events_of(harness, study.study_id)
    [run_started] = [e for e in events if e.event_type == "run.started"]
    assert run_started.request_id is None and run_started.detail["origin"] == "system"
    assert "requested_by" not in run_started.detail
    steps = [e for e in events if e.event_type.startswith("activity.")]
    assert steps and all(e.request_id is None for e in steps)
    assert all(e.detail == {"origin": "system"} for e in steps)
    calls = await calls_of(harness, study.study_id)
    assert all(c.api_request_id is None and c.user_id is None for c in calls)
    document = await trace_of(harness, study.study_id)
    assert cause_gaps(document) == {}


class FlakyExport:
    """``export_report`` that fails permanently once (the stage is held), then is the real one."""

    def __init__(self, harness: Harness) -> None:
        self.real = ExportReport(harness.deps)
        self.calls = 0

    @activity.defn(name="export_report")
    async def run(self, input: ExportReportInput) -> ExportReportOutput:
        self.calls += 1
        if self.calls == 1:
            raise ApplicationError(
                "export_report: the disk is full", type="ProviderUnavailable", non_retryable=True
            )
        return await self.real.run(input)


async def test_a_retry_and_a_cancel_carry_their_own_request(harness: Harness) -> None:
    study = await harness.seed()
    owner = str(study.owner_id)
    service = TemporalWorkflowService(harness.client, task_queue=harness.task_queue)
    flaky = FlakyExport(harness)
    async with harness.worker(export_report=flaky.run):
        started = await harness.start(study, request_id=START, requested_by=owner)
        await approve_everything(harness, started)
        await harness.wait_for(started.handle, lambda s: s.failed_stage is not None, "a failure")
        await service.retry(started.handle.id, RetryRequest(request_id="req-retry", user_id=owner))
        await harness.result(started.handle)
    events = await events_of(harness, study.study_id)
    exports = [e for e in events if e.activity == "export_report"]
    # Each attempt's start row (EVAL_REPORT 167) carries the same request as its end.
    assert [(e.event_type, e.request_id) for e in exports] == [
        ("activity.started", request("assets_review")),
        ("activity.failed", request("assets_review")),
        ("activity.started", "req-retry"),
        ("activity.completed", "req-retry"),
    ]
    assert exports[-1].detail["requested_by"] == owner
    [run_ended] = [e for e in events if e.event_type == "run.ended"]
    assert run_ended.request_id == "req-retry"

    # A cancellation names its request in its reason.
    other = await harness.seed()
    async with harness.worker():
        running = await harness.start(other, request_id="req-start-2", requested_by=owner)
        await harness.wait_awaiting(running.handle, "appraisal_review", 1)
        await service.cancel(running.handle.id, "withdrawn", Origin.of("req-cancel", owner))
        with pytest.raises(WorkflowFailureError):
            await harness.result(running.handle)
    ended = [e for e in await events_of(harness, other.study_id) if e.event_type == "run.ended"]
    assert [(e.request_id, e.detail) for e in ended] == [
        ("req-cancel", {"outcome": "cancelled", "origin": "api", "requested_by": owner})
    ]
    for study_id in (study.study_id, other.study_id):
        assert cause_gaps(await trace_of(harness, study_id)) == {}
