"""Structured-logging context and the timeline's step timings for activities.

Every log record emitted while an activity runs carries ``workflow_id``, ``run_id``,
``activity`` (type), ``activity_id``, ``attempt`` and the ``study_id`` of the activity's
input, bound through
``basis.obs.logging.bound`` (a ``ContextVar``, so concurrent activities never see each
other's fields). Workflow code logs through ``workflow.logger``, which the SDK already
enriches with the workflow id, run id and type and suppresses during replay.

Step starts (EVAL_REPORT 167): before an attempt runs, the interceptor logs ``activity
started`` and records an ``activity.started`` row (the attempt number, the worker's start, the
origin), in its own short transaction like the end row. Temporal writes
``ActivityTaskStarted`` only when an activity closes, and for the last attempt only, and an
OpenTelemetry span reaches its exporter only once it ends: neither can show an attempt that
began and never ended. ``activity_results`` shows the first attempt only (a retry does not
reset it). The start row is what lets the study trace say "attempt N of this step started and
has no end" for every N.

Step timings (docs/api/TIMELINE_AND_AUDIT.md): the same interceptor records one
``study_events`` row per attempt that ends, ``activity.completed``, ``activity.failed`` (with
the error code, docs/ERROR_CODES.md) or ``activity.cancelled``, with the attempt's start on
the worker's clock and its duration measured monotonically, so a step's duration never
depends on two clocks. It is recorded here and not in ``run_once`` because several
activities fail before ``run_once`` runs (a provider error in ``analyze_photo``, an input
that does not parse) and those must be on the timeline too. Temporal's history cannot give
this: ``ActivityTaskStarted`` is written only when the attempts end, so per-attempt timing
exists nowhere else. The row is written in its own short transaction after the attempt,
never inside the activity's; a write that fails is logged and never fails the activity.

The study is the ``study_id`` of the activity's input (every activity input carries one);
an activity without it (none today) is timed in the log only.

What caused the attempt (EVAL_REPORT 166, ``basis.workflow.origin``): the workflow writes the
origin current in the task that scheduled the activity into its ``basis-origin`` header
(:class:`~basis.workflow.origin.OriginWorkflowInbound`, installed here as the worker's workflow
interceptor), and this interceptor binds it into the log context for the attempt: ``origin``
(``api`` or ``system``), ``request_id`` and ``user_id``. Everything the attempt writes reads it
from there: its log lines, the ``study_events`` rows (``request_id``), the ``llm_calls`` rows
(``api_request_id``, ``user_id``) and its own end row. An activity scheduled by an execution
recorded before patch ``request-origin-v1`` has no header and binds none of them.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.worker import (
    ActivityInboundInterceptor,
    ExecuteActivityInput,
    Interceptor,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
)

from basis.db.repositories.study_event import (
    MAX_ERROR_CHARS,
    StudyEventRepository,
    origin_detail,
)
from basis.db.session import session_scope
from basis.errors.codes import E, code_in
from basis.obs.logging import bound
from basis.workflow.origin import OriginWorkflowInbound, from_headers

logger = logging.getLogger(__name__)


class LoggingInterceptor(Interceptor):
    """Bind the activity's identity to the log context and record its timing."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession] | None = None) -> None:
        self._sessionmaker = sessionmaker

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _ActivityLogging(next, self._sessionmaker)

    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor] | None:
        """The workflow side: each scheduled activity carries the origin in a header."""
        return OriginWorkflowInbound


def study_id_of(input: ExecuteActivityInput) -> uuid.UUID | None:
    """The ``study_id`` of the activity's (pydantic) input, when it has one."""
    for arg in getattr(input, "args", None) or ():
        value = getattr(arg, "study_id", None)
        if isinstance(value, str):
            try:
                return uuid.UUID(value)
            except ValueError:
                return None
    return None


class _ActivityLogging(ActivityInboundInterceptor):
    def __init__(
        self,
        next: ActivityInboundInterceptor,
        sessionmaker: async_sessionmaker[AsyncSession] | None,
    ) -> None:
        super().__init__(next)
        self._sessionmaker = sessionmaker

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        info = activity.info()
        study_id = study_id_of(input)
        headers = getattr(input, "headers", None)
        origin = None if not headers else from_headers(headers, activity.payload_converter())
        with bound(
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            activity=info.activity_type,
            activity_id=info.activity_id,
            attempt=info.attempt,
            **({} if study_id is None else {"study_id": str(study_id)}),
            **({} if origin is None else origin.log_fields()),
        ):
            started_at = datetime.now(UTC)
            # The start of every attempt (EVAL_REPORT 167): a log line, and a row on the
            # timeline written before the attempt runs, so an attempt that never ends (a
            # worker killed in attempt 2 as in attempt 1) is still on the record.
            logger.info("activity started")
            await self._record_start(input, started_at)
            # The duration is the attempt's own work, from after its start row was written:
            # the end row's time less the duration then never comes before the start row's.
            clock = time.monotonic()
            try:
                result = await self.next.execute_activity(input)
            except asyncio.CancelledError:
                logger.warning("activity cancelled", extra={"error_code": E.WF_ACTIVITY_CANCELLED})
                await self._record(
                    input, "activity.cancelled", started_at, clock, code=E.WF_ACTIVITY_CANCELLED
                )
                raise
            except BaseException as exc:
                message = str(exc)
                code = code_in(message) or E.WF_UNEXPECTED_ERROR
                error = f"{type(exc).__name__}: {message}"[:MAX_ERROR_CHARS]
                # The one line with the traceback and every correlation field (the study,
                # the execution, the attempt, the code): the SDK's own failure log runs after
                # this interceptor returns, outside the bound context.
                logger.error(
                    "activity failed",
                    extra={
                        "error_code": code,
                        "exception_type": type(exc).__qualname__,
                        "exception_message": message[:MAX_ERROR_CHARS],
                    },
                    exc_info=True,
                )
                await self._record(input, "activity.failed", started_at, clock, code, error)
                raise
            await self._record(input, "activity.completed", started_at, clock)
            return result

    async def _record_start(self, input: ExecuteActivityInput, started_at: datetime) -> None:
        """The ``activity.started`` row of this attempt, in its own short transaction; a
        write that fails is logged and never stops the attempt (its end row says the
        rest)."""
        if self._sessionmaker is None:
            return
        study_id = study_id_of(input)
        if study_id is None:
            return
        info = activity.info()
        try:
            async with session_scope(self._sessionmaker) as session:
                await StudyEventRepository(session).record(
                    study_id,
                    "activity.started",
                    actor="system",
                    workflow_id=info.workflow_id,
                    run_id=info.workflow_run_id,
                    activity=info.activity_type,
                    activity_id=info.activity_id,
                    attempt=info.attempt,
                    started_at=started_at,
                    detail=origin_detail() or None,
                )
        except Exception:  # the attempt matters more than the bookkeeping
            logger.warning("could not record the activity start", exc_info=True)

    async def _record(
        self,
        input: ExecuteActivityInput,
        event_type: str,
        started_at: datetime,
        clock: float,
        code: str | None = None,
        error: str | None = None,
    ) -> None:
        duration_ms = int((time.monotonic() - clock) * 1000)
        logger.info("activity %s", event_type.split(".", 1)[1], extra={"duration_ms": duration_ms})
        if self._sessionmaker is None:
            return
        study_id = study_id_of(input)
        if study_id is None:
            return
        info = activity.info()
        try:
            async with session_scope(self._sessionmaker) as session:
                await StudyEventRepository(session).record(
                    study_id,
                    event_type,
                    actor="system",
                    workflow_id=info.workflow_id,
                    run_id=info.workflow_run_id,
                    activity=info.activity_type,
                    activity_id=info.activity_id,
                    attempt=info.attempt,
                    started_at=started_at,
                    duration_ms=duration_ms,
                    code=code,
                    # The attempt's origin (``api`` or ``system``, EVAL_REPORT 166): the trace
                    # tells a step no request caused from one whose request was not carried.
                    detail={
                        **({"error": error} if error else {}),
                        **origin_detail(),
                    }
                    or None,
                )
        except Exception:  # the activity's outcome matters more than the bookkeeping
            logger.warning("could not record the activity event", exc_info=True)
