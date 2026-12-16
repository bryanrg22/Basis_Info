"""``GET /v1/ops/studies/{id}/trace``: one study's whole trace, for platform operators
(docs/api/STUDY_TRACE.md, EVAL_REPORT 164). The document is built by
:func:`basis.audit.study_trace.build_trace`; these models are its contract (a unit test
validates the builder's output against them)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from basis.api.schemas.common import ResponseModel

TraceKind = Literal[
    "run",
    "stage",
    "step",
    "model_call",
    "external_call",
    "user_action",
    "operator_action",
    "model_change",
    "system",
    "input",
    "output",
    "signature",
    "alert",
    "client_error",
    "gather",
    "capture",
    "picture",
]
TraceStatus = Literal["ok", "error", "cancelled", "open"]


class TraceActorOut(ResponseModel):
    type: str = Field(description="`engineer`, `operator`, `model` or `system`.")
    user_id: uuid.UUID | None = Field(description="The person (`users.id`), when one acted.")
    display: str | None = Field(
        description="The person's display name, else their email, as the users table has it."
    )


class TraceRunRefOut(ResponseModel):
    id: uuid.UUID | None = Field(description="`runs.id`; null when the row is unknown.")
    run_id: str | None = Field(description="Temporal's run id; null when unknown.")


class TraceStepRefOut(ResponseModel):
    activity: str | None = Field(description="The activity's name (`analyze_photo`).")
    activity_id: str | None = Field(
        description="The step (`analyze_photo:<document id>:r1`); null on a call that could "
        "not be tied to a step."
    )
    attempt: int | None = Field(description="The attempt; null on a step with no end row.")


class TraceEntryOut(ResponseModel):
    """One thing that happened. Every entry has this envelope, whatever its kind."""

    seq: int = Field(description="Position in the trace, from 1.")
    parent_seq: int | None = Field(
        description="The step attempt a call is nested under, or the first event of the API "
        "request that made it; null at the top level."
    )
    depth: int = Field(description="0 at the top level, 1 under a step attempt or a request.")
    at: datetime = Field(
        description="When it began, on the database clock: the row's time minus its "
        "measured duration for a step attempt and a call, the row's time otherwise."
    )
    recorded_at: datetime = Field(description="When the row was written (database clock).")
    kind: TraceKind
    name: str = Field(
        description="An event's type (`review.decided`), a step's activity id, a call's "
        "operation and model (`chat <model>`), or `<table>.row` for a row no event stands for."
    )
    actor: TraceActorOut
    org_id: uuid.UUID = Field(
        description="The row's firm: its own `org_id` for an event and a call (migration "
        "0044, held to the study's by a foreign key), the study's for any other row."
    )
    study_id: uuid.UUID
    stage: str | None = Field(description="The study's stage on the row, when it carries one.")
    revision: int | None
    run: TraceRunRefOut | None = Field(description="The execution, where the row names one.")
    step: TraceStepRefOut | None = Field(description="On a step attempt and on a call.")
    duration_ms: int | None = Field(
        description="A step attempt's duration, a call's elapsed time, a stage visit's "
        "length, a gather's or capture's started-to-finished time."
    )
    status: TraceStatus | None = Field(
        description="`ok`, `error`, `cancelled`, or `open` (started, no end recorded); null "
        "when the row says nothing about an outcome."
    )
    code: str | None = Field(description="The row's `BASIS-<AREA>-<nnn>` code, if it has one.")
    request_id: str | None = Field(
        description="The API request (its `X-Request-Id`) that wrote the row or caused it: "
        "for a step and a call in a run, the request that started the run or moved it on "
        "(EVAL_REPORT 166). Never a provider's request id (`detail.provider_request_id`)."
    )
    ids: dict[str, Any] = Field(
        description="`source` (the table) and `id` (the row), and the ids it links to: "
        "`event_seq`, `entity_type`/`entity_id`, `document_id`, `review_id`, `correction_id`, "
        "`signature_id`, `client_error_id`, `gather_id`, `capture_id`, `call_id`, `parent_id`."
    )
    detail: dict[str, Any] = Field(
        description="The row's own facts (docs/api/STUDY_TRACE.md section 4)."
    )


class TraceOrgOut(ResponseModel):
    id: uuid.UUID
    name: str | None


class TraceCreatorOut(ResponseModel):
    user_id: uuid.UUID | None
    display: str | None


class TraceRunOut(ResponseModel):
    id: uuid.UUID
    run_id: str = Field(description="Temporal's run id.")
    workflow_id: str
    workflow_version: str
    input_revision: int
    started_at: datetime
    ended_at: datetime | None
    outcome: str | None


class TraceStudyOut(ResponseModel):
    id: uuid.UUID
    name: str = Field(description="The study's property name.")
    status: str
    stage: str
    revision: int
    created_at: datetime
    purged_at: datetime | None
    failure_code: str | None
    org: TraceOrgOut
    created_by: TraceCreatorOut
    workflow_id: str | None
    runs: list[TraceRunOut]


class TraceVerdictOut(ResponseModel):
    complete: bool = Field(
        description="True only when no gap is open. Never true when the stored files the "
        "trace names were not all opened."
    )
    healthy: bool = Field(description="True only when no problem is open.")
    open_gaps: int
    open_problems: int
    files_checked: bool = Field(description="Every stored file the trace names was opened.")
    summary: str


class TraceFindingItemOut(ResponseModel):
    entry: int | None = Field(description="The entry's `seq`; null when it is about no one entry.")
    name: str | None
    id: str | None = Field(description="The entry's row id.")
    open: bool = Field(description="False when a later row resolved it.")
    reason: str


class TraceFindingOut(ResponseModel):
    code: str
    what: str = Field(description="What the code means.")
    count: int
    open: int
    items: list[TraceFindingItemOut] = Field(description="At most 200; `more` counts the rest.")
    more: int


class TraceSumsOut(ResponseModel):
    steps: int
    step_attempts: int
    step_failures: int = Field(description="Attempts that failed or were cancelled.")
    step_ms: int
    step_ms_max: int
    model_calls: int = Field(
        description="Model call rows: one an attempt since EVAL_REPORT 168 (minus "
        "`retried_attempts`, the logical calls)."
    )
    external_calls: int = Field(description="Paid calls that are not model calls.")
    call_errors: int
    retried_attempts: int = Field(
        description="Attempts followed by a retry on the same host or a fallback to the other "
        "(EVAL_REPORT 168)."
    )
    cancelled_calls: int = Field(description="Call attempts the caller cancelled.")
    developer_only_calls: int = Field(
        description="Failed attempts the provider reported no usage for: cost 0, shown to "
        "Basis developers only."
    )
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int
    reasoning_output_tokens: int
    cost_usd: str = Field(description="Dollars, as a decimal string.")
    call_latency_ms: int


class TraceStudyTotalsOut(TraceSumsOut):
    entries: int
    events: int
    event_types: int
    first_at: datetime | None
    last_at: datetime | None
    span_ms: int | None
    runs: int
    files_named: int


class TraceStageTotalsOut(TraceSumsOut):
    stage: str | None
    visits: int
    time_ms: int = Field(description="The closed visits' lengths, summed.")
    review_wait_ms: int


class TraceStepTotalsOut(TraceSumsOut):
    activity: str | None


class TraceTotalsOut(ResponseModel):
    study: TraceStudyTotalsOut
    by_kind: dict[str, int]
    by_event: dict[str, int] = Field(description="The timeline's events by type.")
    by_stage: list[TraceStageTotalsOut]
    by_step: list[TraceStepTotalsOut]


class TracePayloadsOut(ResponseModel):
    requested: bool
    included: int
    truncated: int
    omitted: int = Field(description="Left out because the total cap was reached.")
    missing: int = Field(description="Asked for and not read (not in storage).")
    bytes: int
    max_bytes_each: int
    max_bytes_total: int


class TracePictureCountsOut(ResponseModel):
    saved: int
    missing: int
    bytes: int = Field(description="The saved pictures' bytes, as recorded.")


class TracePicturesOut(TracePictureCountsOut):
    """The step pictures the trace lists (EVAL_REPORT 170): the ``step_pictures`` rows, never
    a guess from what storage holds."""

    by_source: dict[str, TracePictureCountsOut] = Field(
        description="By source: `lidar`, `capture`, `photo`."
    )


class TraceRequestOut(ResponseModel):
    """One API request id on the trace and what it reached (EVAL_REPORT 166)."""

    request_id: str
    user_ids: list[uuid.UUID] = Field(
        description="The users its entries name (an engineer's action, a call, a run's "
        "`requested_by`)."
    )
    first_seq: int = Field(description="Its first entry's `seq`.")
    last_seq: int = Field(description="Its last entry's `seq`.")
    first_at: datetime
    events: int = Field(description="Its entries other than step attempts and calls.")
    steps: int = Field(description="The step attempts it caused.")
    calls: int = Field(description="The paid calls it caused.")
    cost_usd: str = Field(description="What those calls cost: dollars, as a decimal string.")
    runs_started: list[uuid.UUID] = Field(description="The runs (`runs.id`) it started.")


class StudyTraceOut(ResponseModel):
    schema_version: int
    generated_at: datetime
    study: TraceStudyOut
    verdict: TraceVerdictOut
    entries: list[TraceEntryOut] = Field(description="This page's entries, in trace order.")
    totals: TraceTotalsOut = Field(description="Of the whole trace, not of the page.")
    requests: list[TraceRequestOut] = Field(
        description="Every API request id on the whole trace, in order of its first entry."
    )
    problems: list[TraceFindingOut] = Field(description="What the rows say went wrong.")
    gaps: list[TraceFindingOut] = Field(
        description="What the trace cannot show, or what does not add up."
    )
    not_checked: list[str] = Field(description="What a trace with no gap still does not prove.")
    known_limits: list[str]
    matching: str = Field(description="The rule that nests a call under a step attempt.")
    clock: str
    payloads: TracePayloadsOut
    pictures: TracePicturesOut
    next_cursor: int | None = Field(
        default=None, description="The last entry's `seq` when more follow; null on the last page."
    )
