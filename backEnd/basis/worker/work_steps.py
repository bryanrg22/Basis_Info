"""The steps of a gather or a capture, on the study's timeline and in the log (EVAL_REPORT 167).

The public-records gather (``python -m basis.geo``) and the property capture
(``python -m basis.capture``) run as their own Temporal workflows, outside the study workflow
and its activity interceptor (:mod:`basis.worker.interceptors`). Before this module they wrote
that a gather or capture was requested, started and finished, and nothing in between, and
their log lines named neither the study, the firm nor the request that asked for them.

Two pieces, one vocabulary:

* :class:`WorkStepInterceptor`, installed on the geo and capture workers: for every activity
  attempt it finds the gather or capture its input names (``gather_id`` / ``capture_id``),
  reads the row (:func:`pg_resolver`: the study, the study's firm, the user who asked, and the
  API request id on the row's ``geo.requested`` / ``capture.requested`` event, which the API
  wrote in the request that asked) and binds them into the log context: every line the attempt
  logs, and every timeline row it writes (``study_events.request_id`` is read from that
  context), carries ``study_id``, ``org_id``, ``gather_id`` or ``capture_id``, ``request_id``,
  ``user_id`` and the attempt's Temporal ids. The attempt is itself the outer step.
* :class:`StepRecorder`, used by the gatherer (:mod:`basis.geo.gather`) and the capture runner
  (:mod:`basis.capture.runner`) around each source or part: ``<prefix>.step_started`` before
  it, ``<prefix>.step_ended`` after it with the worker's start, the duration (monotonic), the
  outcome and the code, and a log line for each.

The two rows of one step share ``detail.step_id``; an inner step names the step it runs in
(``detail.parent_step_id``). The start is a row of its own, written before the step runs, so a
step whose worker died is on the record as started and never ended: the established practice
for a long operation's audit entries (a first entry when it starts, a last when it ends,
linked by one id), where an OpenTelemetry span reaches its exporter only once it ends and
Temporal writes ``ActivityTaskStarted`` only when an activity closes. Each row is written in
its own short transaction; a write that fails is logged and never fails the gather or the
capture.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput, Interceptor

from basis.errors.codes import code_in
from basis.obs.logging import bound, get_context

logger = logging.getLogger(__name__)

Prefix = Literal["geo", "capture"]
#: The work's table name (``entity_type``) and its id's name, by prefix.
WORK: Final[Mapping[str, tuple[str, str]]] = {
    "geo": ("geo_gather", "gather_id"),
    "capture": ("property_capture", "capture_id"),
}
STARTED: Final = "step_started"
ENDED: Final = "step_ended"
#: The log context key of the step a line was written in (an inner step's parent).
STEP_KEY: Final = "work_step_id"
STEP_NAME_KEY: Final = "work_step"

# Outcomes a step ends with. ``ok``: it did what it was for; ``none``: the source had nothing
# at the point; ``blank``: the source answered outside its coverage; ``failed``: the source or
# part did not work and the work went on (its code says why); ``error``: an exception ended the
# step and the work with it; ``cancelled``; ``paused``: the capture waits to go on.
OK: Final = "ok"
FAILED: Final = "failed"
ERROR: Final = "error"
CANCELLED: Final = "cancelled"
PAUSED: Final = "paused"
OUTCOMES: Final = frozenset({OK, "none", "blank", FAILED, ERROR, CANCELLED, PAUSED})
#: Outcomes logged at INFO; the others at WARNING.
QUIET_OUTCOMES: Final = frozenset({OK, "none", "blank", PAUSED})

#: ``(study_id, event_type, fields)``: writes one timeline row; ``fields`` are
#: :meth:`basis.db.repositories.study_event.StudyEventRepository.record`'s keywords.
StepSink = Callable[[uuid.UUID, str, dict[str, Any]], Awaitable[None]]
#: An exception that ended a step, as ``(outcome, code)``; None for the default reading.
Classify = Callable[[BaseException], tuple[str, str | None] | None]


@dataclass(frozen=True, slots=True)
class WorkRef:
    prefix: Prefix
    work_id: uuid.UUID
    study_id: uuid.UUID


@dataclass(slots=True)
class StepHandle:
    """What the code in a step says about how it ended (:meth:`mark`)."""

    name: str
    step_id: str
    outcome: str | None = None
    code: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def mark(self, outcome: str, code: str | None = None, **detail: Any) -> None:
        self.outcome, self.code = outcome, code
        self.detail.update(detail)


_current: ContextVar[StepHandle | None] = ContextVar("basis_work_step", default=None)


def _activity_columns() -> dict[str, Any]:
    """The Temporal ids of the attempt the step runs in, when it runs in one."""
    if not activity.in_activity():
        return {}
    info = activity.info()
    return {
        "workflow_id": info.workflow_id,
        "run_id": info.workflow_run_id,
        "activity": info.activity_type,
        "activity_id": info.activity_id,
        "attempt": info.attempt,
    }


def default_outcome(exc: BaseException) -> tuple[str, str | None]:
    """An exception's outcome: cancelled, or an error with the code it carries (a
    ``code`` attribute, else a ``BASIS-...`` code in its message)."""
    if isinstance(exc, asyncio.CancelledError):
        return CANCELLED, None
    code = getattr(exc, "code", None)
    return ERROR, code if isinstance(code, str) else code_in(str(exc))


class StepRecorder:
    """Records the steps of one gather or capture (module doc). :meth:`off` records nothing."""

    def __init__(
        self,
        sink: StepSink | None,
        ref: WorkRef | None,
        *,
        classify: Classify | None = None,
        prefix: str | None = None,
    ) -> None:
        self._sink = sink
        self._ref = ref
        self._classify = classify
        self._prefix = prefix or ("work" if ref is None else ref.prefix)

    @classmethod
    def off(cls, prefix: str | None = None) -> StepRecorder:
        """Log lines only: no study to write the rows on."""
        return cls(None, None, prefix=prefix)

    def mark(self, outcome: str, code: str | None = None, **detail: Any) -> None:
        """Say how the innermost open step ends (a source failed, a part did not work)."""
        handle = _current.get()
        if handle is not None:
            handle.mark(outcome, code, **detail)

    async def _write(self, event_type: str, fields: dict[str, Any]) -> None:
        if self._sink is None or self._ref is None:
            return
        try:
            await self._sink(self._ref.study_id, event_type, fields)
        except Exception:  # the work matters more than the bookkeeping
            logger.warning("could not record the step event", exc_info=True)

    @asynccontextmanager
    async def step(self, name: str, **detail: Any) -> AsyncIterator[StepHandle]:
        """One step: its start row and line, the body, its end row and line. An exception in
        the body ends the step (its outcome from ``classify``, else :func:`default_outcome`)
        and is raised again."""
        ref = self._ref
        prefix = self._prefix
        handle = StepHandle(name=name, step_id=str(uuid.uuid4()))
        parent = get_context().get(STEP_KEY)
        base: dict[str, Any] = {"step": name, "step_id": handle.step_id}
        if parent is not None:
            base["parent_step_id"] = parent
        base.update({k: v for k, v in detail.items() if v is not None})
        if ref is not None:
            base[WORK[ref.prefix][1]] = str(ref.work_id)
        columns: dict[str, Any] = _activity_columns()
        if ref is not None:
            columns.update(entity_type=WORK[ref.prefix][0], entity_id=ref.work_id)
        started_at = datetime.now(UTC)
        with bound(**{STEP_KEY: handle.step_id, STEP_NAME_KEY: name}):
            logger.info("%s step started", prefix, extra={"step_detail": base})
            await self._write(
                f"{prefix}.{STARTED}", {**columns, "started_at": started_at, "detail": base}
            )
            clock = time.monotonic()
            token = _current.set(handle)
            message: str | None = None
            try:
                yield handle
            except BaseException as exc:
                # The exception is how the step ended, whatever the body marked before it.
                read = None if self._classify is None else self._classify(exc)
                outcome, code = read if read is not None else default_outcome(exc)
                handle.outcome, handle.code = outcome, code or handle.code
                # The row names the exception's type only: its message can name a page or a
                # host, and the timeline is the firm's. The message is on the log line.
                handle.detail.setdefault("error", type(exc).__name__)
                message = str(exc)[:500]
                raise
            finally:
                _current.reset(token)
                duration_ms = int((time.monotonic() - clock) * 1000)
                outcome = handle.outcome or OK
                ended = {**base, **handle.detail, "outcome": outcome}
                level = logging.INFO if outcome in QUIET_OUTCOMES else logging.WARNING
                logger.log(
                    level,
                    "%s step ended",
                    prefix,
                    extra={
                        "duration_ms": duration_ms,
                        "outcome": outcome,
                        "error_code": handle.code,
                        "exception_message": message,
                        "step_detail": ended,
                    },
                )
                # The end row is written even when the step was cancelled: the cancellation
                # is what it records (a write cut short by it is logged).
                await self._write(
                    f"{prefix}.{ENDED}",
                    {
                        **columns,
                        "started_at": started_at,
                        "duration_ms": duration_ms,
                        "code": handle.code,
                        "detail": ended,
                    },
                )


# --------------------------------------------------------------------------- the worker side


@dataclass(frozen=True, slots=True)
class WorkContext:
    """Who and what a gather or capture belongs to, read from its row."""

    study_id: uuid.UUID
    org_id: uuid.UUID | None
    request_id: str | None
    user_id: uuid.UUID | None

    def log_fields(self) -> dict[str, Any]:
        fields: dict[str, Any] = {"study_id": str(self.study_id)}
        if self.org_id is not None:
            fields["org_id"] = str(self.org_id)
        if self.request_id is not None:
            # The request that asked for the work, as the study worker binds a run's
            # (EVAL_REPORT 166). No request id found: no origin is claimed either.
            fields["request_id"] = self.request_id
            fields["origin"] = "api"
        if self.user_id is not None:
            fields["user_id"] = str(self.user_id)
        return fields


Resolver = Callable[[Prefix, uuid.UUID], Awaitable[WorkContext | None]]


def work_of(input: ExecuteActivityInput) -> tuple[Prefix, uuid.UUID] | None:
    """The gather or capture an activity's input names (``gather_id`` / ``capture_id``)."""
    for arg in getattr(input, "args", None) or ():
        for prefix, (_table, key) in WORK.items():
            value = getattr(arg, key, None)
            if isinstance(value, str):
                try:
                    return prefix, uuid.UUID(value)  # type: ignore[return-value]
                except ValueError:
                    return None
    return None


def pg_resolver(sessionmaker: async_sessionmaker[AsyncSession]) -> Resolver:
    """Reads the work's row, its study's firm and the request id of its requested event."""
    from basis.db.models import GeoGather, PropertyCapture, Study, StudyEvent
    from basis.db.session import session_scope

    async def resolve(prefix: Prefix, work_id: uuid.UUID) -> WorkContext | None:
        model: Any = GeoGather if prefix == "geo" else PropertyCapture
        async with session_scope(sessionmaker) as session:
            row = await session.get(model, work_id)
            if row is None:
                return None
            org_id = await session.scalar(select(Study.org_id).where(Study.id == row.study_id))
            request_id = await session.scalar(
                select(StudyEvent.request_id)
                .where(
                    StudyEvent.study_id == row.study_id,
                    StudyEvent.event_type == f"{prefix}.requested",
                    StudyEvent.entity_id == work_id,
                )
                .order_by(StudyEvent.seq)
                .limit(1)
            )
            return WorkContext(
                study_id=row.study_id,
                org_id=org_id,
                request_id=request_id,
                user_id=row.requested_by,
            )

    return resolve


def result_outcome(result: Any) -> tuple[str, str | None]:
    """An attempt's outcome from what the activity returned: a gather's ``status``
    (``succeeded``, ``failed``, or the status it already had) or a capture step's (``done``,
    ``failed``, ``waiting``)."""
    status = getattr(result, "status", None)
    code = getattr(result, "code", None)
    code = code if isinstance(code, str) else None
    if status in ("succeeded", "done", None):
        return OK, code
    if status == "waiting":
        return PAUSED, code
    if status == "failed":
        return FAILED, code
    return str(status), code


class WorkStepInterceptor(Interceptor):
    """The geo and capture workers' activity interceptor (module doc)."""

    def __init__(self, resolve: Resolver | None, sink: StepSink | None) -> None:
        self._resolve = resolve
        self._sink = sink

    def intercept_activity(self, next: ActivityInboundInterceptor) -> ActivityInboundInterceptor:
        return _WorkActivity(next, self._resolve, self._sink)


class _WorkActivity(ActivityInboundInterceptor):
    def __init__(
        self, next: ActivityInboundInterceptor, resolve: Resolver | None, sink: StepSink | None
    ) -> None:
        super().__init__(next)
        self._resolve = resolve
        self._sink = sink

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        info = activity.info()
        fields: dict[str, Any] = {
            "workflow_id": info.workflow_id,
            "run_id": info.workflow_run_id,
            "activity": info.activity_type,
            "activity_id": info.activity_id,
            "attempt": info.attempt,
        }
        work = work_of(input)
        context: WorkContext | None = None
        if work is not None:
            fields[WORK[work[0]][1]] = str(work[1])
            if self._resolve is not None:
                try:
                    context = await self._resolve(*work)
                except Exception:
                    logger.warning("could not read the work's study and request", exc_info=True)
        if context is not None:
            fields.update(context.log_fields())
        recorder = (
            StepRecorder(self._sink, WorkRef(work[0], work[1], context.study_id))
            if work is not None and context is not None
            else StepRecorder.off(None if work is None else work[0])
        )
        with bound(**fields):
            async with recorder.step(info.activity_type, level="attempt") as handle:
                result = await self.next.execute_activity(input)
                outcome, code = result_outcome(result)
                handle.mark(outcome, code)
                return result
