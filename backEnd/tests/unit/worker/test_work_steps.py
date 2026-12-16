"""Step starts and the steps of a gather or capture (EVAL_REPORT 167).

* The study worker's interceptor logs ``activity started`` before every attempt runs, with the
  attempt number bound, and before the attempt's own lines (attempt 1 and a retry alike).
* :class:`~basis.worker.work_steps.StepRecorder`: a start row before the body and an end row
  after it, sharing a step id; an inner step names its parent; the outcome the body marks, or
  the one an exception gives (a code attribute, a code in the message, cancelled, or what the
  work's own ``classify`` says); a sink that fails never fails the work; ``off`` writes
  nothing; a failed step logs at WARNING.
* :class:`~basis.worker.work_steps.WorkStepInterceptor`: every line of an attempt carries the
  study, the firm, the gather or capture, the request and the user the resolver found, and the
  attempt is itself a step; an attempt whose work cannot be resolved still runs, unrecorded; an
  exception ends the attempt step as an error and is raised again.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid
from typing import Any

import pytest
from temporalio.testing import ActivityEnvironment
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput

from basis.errors.codes import E
from basis.obs.logging import get_context
from basis.worker.interceptors import LoggingInterceptor
from basis.worker.work_steps import (
    StepRecorder,
    WorkContext,
    WorkRef,
    WorkStepInterceptor,
    default_outcome,
    result_outcome,
    work_of,
)

STUDY, WORK = uuid.uuid4(), uuid.uuid4()


class Sink:
    def __init__(self, fail: bool = False) -> None:
        self.rows: list[tuple[uuid.UUID, str, dict[str, Any]]] = []
        self.fail = fail

    async def __call__(self, study_id: uuid.UUID, event_type: str, fields: dict[str, Any]) -> None:
        if self.fail:
            raise RuntimeError("database unavailable")
        self.rows.append((study_id, event_type, fields))

    def detail(self, i: int) -> dict[str, Any]:
        return dict(self.rows[i][2]["detail"])


def recorder(sink: Sink, **kw: Any) -> StepRecorder:
    return StepRecorder(sink, WorkRef("geo", WORK, STUDY), **kw)


class Coded(Exception):
    code = "BASIS-GEO-003"


def env(attempt: int = 1) -> ActivityEnvironment:
    environment = ActivityEnvironment()
    environment.info = dataclasses.replace(
        environment.info, attempt=attempt, activity_type="gather_public_geo"
    )
    return environment


class Next(ActivityInboundInterceptor):
    def __init__(self, body: Any) -> None:
        self.body = body

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        return await self.body()


def call_input(arg: Any) -> ExecuteActivityInput:
    return ExecuteActivityInput(fn=lambda: None, args=[arg], executor=None, headers={})


@dataclasses.dataclass
class GatherArg:
    gather_id: str


@dataclasses.dataclass
class Result:
    status: str
    code: str | None = None


class Lines(logging.Handler):
    """Each line with the log context bound when it was written (what the JSON formatter adds
    to it: ``basis.obs.logging``)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[tuple[logging.LogRecord, dict[str, Any]]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append((record, get_context()))


@pytest.fixture
def lines() -> Any:
    handler = Lines()
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


# ------------------------------------------------------------------ the study worker's start line


@pytest.mark.parametrize("attempt", [1, 2, 5])
async def test_every_attempt_logs_its_start_before_it_runs(attempt: int, lines: Lines) -> None:
    async def body() -> str:
        logging.getLogger("basis.activities.test").info("the attempt's own line")
        return "done"

    interceptor = LoggingInterceptor().intercept_activity(Next(body))
    assert await env(attempt).run(interceptor.execute_activity, call_input(object())) == "done"
    found = [(r.getMessage(), c.get("attempt")) for r, c in lines.lines]
    assert found == [
        ("activity started", attempt),
        ("the attempt's own line", attempt),
        ("activity completed", attempt),
    ]


async def test_an_attempt_that_never_returns_has_logged_its_start(lines: Lines) -> None:
    """The line a killed attempt leaves: written before the body, whatever the body does."""
    entered = asyncio.Event()

    async def body() -> None:
        entered.set()
        await asyncio.Event().wait()

    interceptor = LoggingInterceptor().intercept_activity(Next(body))
    task = asyncio.ensure_future(env(3).run(interceptor.execute_activity, call_input(object())))
    await entered.wait()
    assert [(r.getMessage(), c.get("attempt")) for r, c in lines.lines] == [("activity started", 3)]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# ------------------------------------------------------------------ the recorder


async def test_a_step_writes_a_start_row_before_its_body_and_an_end_row_after() -> None:
    sink = Sink()
    seen: list[int] = []
    async with recorder(sink).step("parcels", source="layer", year=None) as handle:
        seen.append(len(sink.rows))
        handle.mark("none", E.GEO_NO_PARCEL, features=0)
    assert seen == [1]
    (s1, start_type, start), (s2, end_type, end) = sink.rows
    assert (s1, s2, start_type, end_type) == (STUDY, STUDY, "geo.step_started", "geo.step_ended")
    assert start["detail"] == {
        "step": "parcels",
        "step_id": handle.step_id,
        "source": "layer",
        "gather_id": str(WORK),
    }  # year None is left out
    assert end["detail"] == {**start["detail"], "features": 0, "outcome": "none"}
    assert end["code"] == E.GEO_NO_PARCEL and end["started_at"] == start["started_at"]
    assert end["duration_ms"] >= 0 and "duration_ms" not in start
    for row in (start, end):
        assert row["entity_type"] == "geo_gather" and row["entity_id"] == WORK
        assert "activity_id" not in row  # not in an activity


async def test_an_inner_step_names_its_parent_and_the_mark_goes_to_the_innermost() -> None:
    sink = Sink()
    steps = recorder(sink)
    async with steps.step("lidar") as outer:
        async with steps.step("lidar source", source="usgs"):
            steps.mark("failed", E.GEO_LIDAR_UNREADABLE)
    inner_end, outer_end = sink.detail(2), sink.detail(3)
    assert inner_end["parent_step_id"] == outer.step_id
    assert inner_end["outcome"] == "failed" and outer_end["outcome"] == "ok"
    assert "parent_step_id" not in outer_end
    assert get_context() == {}  # nothing left bound


@pytest.mark.parametrize(
    ("exc", "outcome", "code"),
    [
        (Coded("no"), "error", "BASIS-GEO-003"),
        (RuntimeError("bad [BASIS-GEO-009]"), "error", "BASIS-GEO-009"),
        (ValueError("plain"), "error", None),
        (asyncio.CancelledError(), "cancelled", None),
    ],
)
async def test_an_exception_ends_the_step_and_is_raised_again(
    exc: BaseException, outcome: str, code: str | None
) -> None:
    sink = Sink()
    with pytest.raises(type(exc)):
        async with recorder(sink).step("imagery") as handle:
            handle.mark("ok")  # the exception, not an earlier mark, says how it ended
            raise exc
    end = sink.rows[-1][2]
    assert end["detail"]["outcome"] == outcome and end["code"] == code
    assert end["detail"]["error"] == type(exc).__name__  # never the message: it can name a host
    assert default_outcome(exc) == (outcome, code)


async def test_the_works_own_reading_of_an_exception_wins() -> None:
    sink = Sink()
    steps = recorder(sink, classify=lambda e: ("paused", "BASIS-CAPTURE-001"))
    with pytest.raises(RuntimeError):
        async with steps.step("locate"):
            raise RuntimeError("signal")
    assert sink.detail(1)["outcome"] == "paused" and sink.rows[1][2]["code"] == "BASIS-CAPTURE-001"


async def test_a_sink_that_fails_never_fails_the_work(caplog: pytest.LogCaptureFixture) -> None:
    ran = False
    async with recorder(Sink(fail=True)).step("parcels"):
        ran = True
    assert ran
    failures = [r for r in caplog.records if r.getMessage() == "could not record the step event"]
    assert len(failures) == 2


async def test_off_writes_nothing_and_still_logs(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="basis.worker.work_steps"):
        async with StepRecorder.off("capture").step("view", label="aerial-close"):
            pass
    assert [r.getMessage() for r in caplog.records] == [
        "capture step started",
        "capture step ended",
    ]


async def test_a_failed_step_logs_at_warning_with_its_code(lines: Lines) -> None:
    async with recorder(Sink()).step("imagery") as handle:
        handle.mark("failed", E.GEO_SOURCE_HTTP)
    (start, start_context), (end, context) = lines.lines
    assert start.levelno == logging.INFO and end.levelno == logging.WARNING
    assert end.error_code == E.GEO_SOURCE_HTTP and end.outcome == "failed"  # type: ignore[attr-defined]
    assert context["work_step"] == "imagery"
    assert context["work_step_id"] == start_context["work_step_id"] == handle.step_id


async def test_an_exceptions_message_is_on_the_log_line_and_not_the_row(lines: Lines) -> None:
    """The timeline is the firm's: a message can name a page or a host, so the row has the
    exception's type and the operators' log line has the message."""
    sink = Sink()
    with pytest.raises(TimeoutError):
        async with recorder(sink).step("locate"):
            raise TimeoutError("navigating to https://maps.example.test/x timed out")
    assert sink.detail(1)["error"] == "TimeoutError"
    assert "example.test" not in str(sink.rows)
    end = lines.lines[-1][0]
    assert end.exception_message == "navigating to https://maps.example.test/x timed out"  # type: ignore[attr-defined]


# ------------------------------------------------------------------ the geo and capture worker side


def test_the_work_an_input_names_and_an_attempts_outcome() -> None:
    assert work_of(call_input(GatherArg(str(WORK)))) == ("geo", WORK)

    @dataclasses.dataclass
    class CaptureArg:
        capture_id: str

    assert work_of(call_input(CaptureArg(str(WORK)))) == ("capture", WORK)
    assert work_of(call_input(GatherArg("not-a-uuid"))) is None
    assert work_of(call_input(object())) is None
    assert result_outcome(Result("succeeded")) == ("ok", None)
    assert result_outcome(Result("done")) == ("ok", None)
    assert result_outcome(None) == ("ok", None)
    assert result_outcome(Result("waiting", "BASIS-CAPTURE-001")) == ("paused", "BASIS-CAPTURE-001")
    assert result_outcome(Result("failed", "BASIS-GEO-009")) == ("failed", "BASIS-GEO-009")


def context(request_id: str | None = "req-geo-1") -> WorkContext:
    return WorkContext(
        study_id=STUDY, org_id=uuid.uuid4(), request_id=request_id, user_id=uuid.uuid4()
    )


async def test_every_line_of_an_attempt_names_the_study_firm_work_request_and_user(
    lines: Lines,
) -> None:
    found = context()
    sink = Sink()
    asked: list[tuple[str, uuid.UUID]] = []
    seen: dict[str, Any] = {}

    async def resolve(prefix: Any, work_id: uuid.UUID) -> WorkContext:
        asked.append((prefix, work_id))
        return found

    async def body() -> Result:
        seen.update(get_context())
        logging.getLogger("basis.geo.gather").info("a source was read")
        return Result("succeeded")

    interceptor = WorkStepInterceptor(resolve, sink).intercept_activity(Next(body))
    result = await env(2).run(interceptor.execute_activity, call_input(GatherArg(str(WORK))))
    assert result == Result("succeeded") and asked == [("geo", WORK)]
    expected = {
        "study_id": str(STUDY),
        "org_id": str(found.org_id),
        "gather_id": str(WORK),
        "request_id": "req-geo-1",
        "origin": "api",
        "user_id": str(found.user_id),
        "attempt": 2,
        "activity": "gather_public_geo",
    }
    assert expected.items() <= seen.items()
    assert seen["work_step"] == "gather_public_geo"
    assert [r.getMessage() for r, _c in lines.lines] == [
        "geo step started",
        "a source was read",
        "geo step ended",
    ]
    for record, bound_then in lines.lines:
        for key, value in expected.items():
            assert bound_then.get(key) == value, (record.getMessage(), key)
    # The attempt is itself a step: a start and an end row, at the attempt's level.
    (_, t1, start), (_, t2, end) = sink.rows
    assert (t1, t2) == ("geo.step_started", "geo.step_ended")
    assert start["detail"]["level"] == "attempt" and start["attempt"] == 2
    assert start["activity"] == "gather_public_geo" and end["detail"]["outcome"] == "ok"
    assert get_context() == {}


async def test_no_request_found_claims_no_origin() -> None:
    seen: dict[str, Any] = {}

    async def resolve(_p: Any, _w: uuid.UUID) -> WorkContext:
        return context(request_id=None)

    async def body() -> Result:
        seen.update(get_context())
        return Result("succeeded")

    interceptor = WorkStepInterceptor(resolve, Sink()).intercept_activity(Next(body))
    await env().run(interceptor.execute_activity, call_input(GatherArg(str(WORK))))
    assert "request_id" not in seen and "origin" not in seen


@pytest.mark.parametrize("resolver", ["missing", "raises", "none"])
async def test_an_attempt_whose_work_cannot_be_read_still_runs_unrecorded(
    resolver: str, caplog: pytest.LogCaptureFixture
) -> None:
    sink = Sink()
    seen: dict[str, Any] = {}

    async def missing(_p: Any, _w: uuid.UUID) -> None:
        return None

    async def raises(_p: Any, _w: uuid.UUID) -> None:
        raise RuntimeError("database unavailable")

    async def body() -> Result:
        seen.update(get_context())
        return Result("succeeded")

    resolve = {"missing": missing, "raises": raises, "none": None}[resolver]
    interceptor = WorkStepInterceptor(resolve, sink).intercept_activity(Next(body))  # type: ignore[arg-type]
    result = await env().run(interceptor.execute_activity, call_input(GatherArg(str(WORK))))
    assert result == Result("succeeded") and sink.rows == []
    assert seen["gather_id"] == str(WORK) and "study_id" not in seen
    warned = [r for r in caplog.records if "could not read the work" in r.getMessage()]
    assert len(warned) == (1 if resolver == "raises" else 0)


async def test_an_exception_ends_the_attempt_step_as_an_error_and_is_raised() -> None:
    sink = Sink()

    async def resolve(_p: Any, _w: uuid.UUID) -> WorkContext:
        return context()

    async def body() -> None:
        raise Coded("the parcel layer is down")

    interceptor = WorkStepInterceptor(resolve, sink).intercept_activity(Next(body))
    with pytest.raises(Coded):
        await env().run(interceptor.execute_activity, call_input(GatherArg(str(WORK))))
    end = sink.rows[-1][2]
    assert end["detail"]["outcome"] == "error" and end["code"] == "BASIS-GEO-003"
