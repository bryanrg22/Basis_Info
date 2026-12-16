"""One study's whole trace: everything recorded about it, in order, as one document
(docs/api/STUDY_TRACE.md, EVAL_REPORT 164). For Basis developers and operators only.

:func:`build_trace` is pure: it takes the study's rows
(:class:`~basis.db.repositories.study_trace.TraceRows`) and, optionally, what opening its
stored files found (:mod:`basis.audit.trace_files`), and returns a versioned document:

* ``study``: the study, its firm, who created it, its workflow and runs;
* ``entries``: one list in which every entry has the same envelope (:data:`ENVELOPE`):
  every ``study_events`` row, every ``llm_calls`` row, a row of ``documents``, ``reviews``,
  ``corrections``, ``report_signatures``, ``client_errors``, ``geo_gathers`` or
  ``property_captures`` that no event stands for, each alert, and each step that was started
  and has no end row (from ``activity_results``). Where an event already stands for a row
  (``document.uploaded``, ``review.decided``, ``correction.recorded``, ``export.written``,
  ``report.signed``, ``client.error``, ``geo.*``, ``capture.*``) the entry is the event,
  carrying the row's facts and ids: never two entries for one thing;
* ``totals``: per stage and per step the time, attempts, failures, calls, tokens and cost;
* ``problems``: what the rows say went wrong (a failed step, a failed call, a failed gather);
* ``gaps``: what the trace cannot show or what does not add up (a step with no end, a call
  that belongs to no recorded step, a file that is missing or no longer matches its sha256,
  a hole in ``seq``), each naming the entry and the reason;
* ``verdict``: ``complete`` is true only when no gap is open, ``healthy`` only when no
  problem is open. A trace whose stored files were not opened is never ``complete``;
* ``not_checked``: what a trace with no gaps still does not prove.

Vocabulary: the envelope follows the OpenTelemetry span model where it fits (a name, a start
``at``, ``duration_ms``, a ``status`` that is unset unless the row says how it ended, a
parent, attributes in ``detail``), and a model call's ``detail`` keeps the ``llm_calls``
column names, which follow the GenAI semantic conventions (docs/api/STUDY_TRACE.md section 8
maps each to its ``gen_ai.*`` attribute).

One clock: ``at`` and ``recorded_at`` are the database's clock. A step attempt's and a call's
``at`` is its row's time minus its measured duration; the worker's own start is in ``detail``.

The matching rule (:data:`MATCHING_RULE`): a call is nested under a step attempt only when
that can be proved, and a call the API made under the first event of the same request.

What caused each row (EVAL_REPORT 166): the API request id (``X-Request-Id``) and its user on
every event, step and call written since migration ``0044`` and patch ``request-origin-v1``;
a step or a run no request caused says so (``origin`` ``system``). ``requests`` lists every
request id the trace holds and what it reached. A row written before the change still reads
as missing (``action_without_request_id``, ``step_without_request_id``,
``call_without_request_id``, ``call_without_user``, ``run_origin_unknown``): the gap closes on
new rows only.

Every attempt of a model call (EVAL_REPORT 168): each attempt is its own ``llm_calls`` row and
entry, linked to its logical call (``detail.logical_call_id``, ``call_attempt``,
``followed_by``); a call whose attempts do not run 1 to n with one final row is a gap
(``call_attempt_missing``, ``call_final_missing``, ``call_attempts_inconsistent``), and a call
recorded before (one row per call, no ``logical_call_id``) is a gap of its own
(``call_attempts_not_recorded``): its failed attempts may have written no row, so the trace
never reads it as complete.

``python -m basis.audit.study_trace <study id>`` prints the trace at a terminal
(:mod:`basis.audit.trace_console`); it reads and never writes.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from basis.audit import timeline
from basis.audit.trace_files import (
    DEFAULT_MAX_PAYLOAD_BYTES,
    DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
    PAYLOAD_ROLES,
    ROLE_PICTURE,
    ROLE_REQUEST,
    ROLE_RESPONSE,
    ROLE_SIGNED_REPORT,
    ROLE_UPLOAD,
    FileRead,
    FileRef,
    export_files,
)
from basis.db.models import LlmCall, Run, StudyEvent, User
from basis.db.repositories.activity_result import COMPLETED, FAILED, RUNNING
from basis.db.repositories.study_trace import TraceRows

SCHEMA_VERSION: Final = 1

# --------------------------------------------------------------------------- vocabulary

KIND_RUN: Final = "run"
KIND_STAGE: Final = "stage"
KIND_STEP: Final = "step"
KIND_MODEL_CALL: Final = "model_call"
KIND_EXTERNAL_CALL: Final = "external_call"
KIND_USER_ACTION: Final = "user_action"
KIND_OPERATOR_ACTION: Final = "operator_action"
KIND_MODEL_CHANGE: Final = "model_change"
KIND_SYSTEM: Final = "system"
KIND_INPUT: Final = "input"
KIND_OUTPUT: Final = "output"
KIND_SIGNATURE: Final = "signature"
KIND_ALERT: Final = "alert"
KIND_CLIENT_ERROR: Final = "client_error"
KIND_GATHER: Final = "gather"
KIND_CAPTURE: Final = "capture"
KIND_PICTURE: Final = "picture"
KINDS: Final = (
    KIND_RUN,
    KIND_STAGE,
    KIND_STEP,
    KIND_MODEL_CALL,
    KIND_EXTERNAL_CALL,
    KIND_USER_ACTION,
    KIND_OPERATOR_ACTION,
    KIND_MODEL_CHANGE,
    KIND_SYSTEM,
    KIND_INPUT,
    KIND_OUTPUT,
    KIND_SIGNATURE,
    KIND_ALERT,
    KIND_CLIENT_ERROR,
    KIND_GATHER,
    KIND_CAPTURE,
    KIND_PICTURE,
)

STATUS_OK: Final = "ok"
STATUS_ERROR: Final = "error"
STATUS_CANCELLED: Final = "cancelled"
STATUS_OPEN: Final = "open"  # started, no end recorded
STATUSES: Final = (STATUS_OK, STATUS_ERROR, STATUS_CANCELLED, STATUS_OPEN)

ENVELOPE: Final = (
    "seq",
    "parent_seq",
    "depth",
    "at",
    "recorded_at",
    "kind",
    "name",
    "actor",
    "org_id",
    "study_id",
    "stage",
    "revision",
    "run",
    "step",
    "duration_ms",
    "status",
    "code",
    "request_id",
    "ids",
    "detail",
)

CHECK_NOT_CHECKED: Final = "not_checked"
CHECK_OK: Final = "ok"
CHECK_NO_HASH: Final = "no_hash"  # present; the row recorded no sha256 to compare
CHECK_MISSING: Final = "missing"
CHECK_MISMATCH: Final = "mismatch"
CHECK_UNREADABLE: Final = "unreadable"
CHECK_PURGED: Final = "purged"  # missing, and the retention purge deleted the study's files

#: An event type that is exactly this is this kind; then the prefixes; then the actor.
_EVENT_KIND: Final = {
    "run.started": KIND_RUN,
    "run.ended": KIND_RUN,
    "stage.entered": KIND_STAGE,
    "gate.opened": KIND_STAGE,
    "stage.failed": KIND_STAGE,
    "stage.failure_cleared": KIND_STAGE,
    "study.stalled": KIND_STAGE,
    "document.uploaded": KIND_INPUT,
    "export.written": KIND_OUTPUT,
    "report.signed": KIND_SIGNATURE,
    "client.error": KIND_CLIENT_ERROR,
}
_PREFIX_KIND: Final = (
    ("activity.", KIND_STEP),
    ("geo.", KIND_GATHER),
    ("capture.", KIND_CAPTURE),
)
_ACTOR_KIND: Final = {
    "engineer": KIND_USER_ACTION,
    "operator": KIND_OPERATOR_ACTION,
    "model": KIND_MODEL_CHANGE,
    "system": KIND_SYSTEM,
}
_EVENT_STATUS: Final = {
    "activity.completed": STATUS_OK,
    "activity.failed": STATUS_ERROR,
    "activity.cancelled": STATUS_CANCELLED,
    "stage.failed": STATUS_ERROR,
    "study.stalled": STATUS_ERROR,
    "corrections.refused": STATUS_ERROR,
    "client.error": STATUS_ERROR,
    "geo.completed": STATUS_OK,
    "geo.failed": STATUS_ERROR,
    "geo.source_failed": STATUS_ERROR,
    "capture.completed": STATUS_OK,
    "capture.failed": STATUS_ERROR,
    "capture.part_failed": STATUS_ERROR,
}
#: The events that end a gather or a capture: the entry that carries the row's facts.
_TERMINAL: Final = frozenset({"geo.completed", "geo.failed", "capture.completed", "capture.failed"})
#: The stages in which the workflow works (a visit with no step under it is a gap); at the
#: others the study waits for an engineer, or is done.
PROCESSING_STAGES: Final = frozenset(
    {"extracting", "components_processing", "assets_processing", "exporting"}
)
ROW_STATUS: Final = {
    "succeeded": STATUS_OK,
    "failed": STATUS_ERROR,
    "queued": STATUS_OPEN,
    "running": STATUS_OPEN,
    "waiting": STATUS_OPEN,
}
STUDY_PROCESSING: Final = "processing"
RUN_COMPLETED: Final = "completed"
UNKNOWN_VERSIONS: Final = frozenset({"", "unknown"})
# What started a run or caused a step (basis.workflow.origin; run.started and step end rows).
ORIGIN_SYSTEM: Final = "system"
ORIGINS: Final = frozenset({"api", ORIGIN_SYSTEM})
#: An attempt's start row (basis.worker.interceptors, EVAL_REPORT 167).
STEP_STARTED: Final = "activity.started"
#: A gather's or a capture's step rows (basis.worker.work_steps, EVAL_REPORT 167).
WORK_STEP_STARTED: Final = ".step_started"
WORK_STEP_ENDED: Final = ".step_ended"
#: A work step's outcome as the entry's status (``paused``: none, the capture waits).
_WORK_OUTCOME_STATUS: Final = {
    "ok": STATUS_OK,
    "none": STATUS_OK,
    "blank": STATUS_OK,
    "failed": STATUS_ERROR,
    "error": STATUS_ERROR,
    "cancelled": STATUS_CANCELLED,
    "paused": None,
}
#: The level of a work step that is a whole activity attempt (the interceptor's).
WORK_ATTEMPT: Final = "attempt"

#: Silence longer than this while the workflow should be working is reported.
DEFAULT_QUIET_MS: Final = 120_000
#: A finding lists at most this many entries; its ``count`` is always whole.
MAX_ITEMS_PER_CODE: Final = 200

MATCHING_RULE: Final = (
    "A call (an llm_calls row) is nested under a step attempt when exactly one attempt fits: "
    "the same run (llm_calls.run_id is the runs row whose Temporal run id the attempt's end "
    "row carries), the same activity name, the same attempt number, and the call's row "
    "written inside the attempt's window (from the end row's time minus its duration, to the "
    "end row's time; both the database clock). An attempt that was started and has no end row "
    "(its activity.started row, with its attempt number; else activity_results, for any "
    "attempt number) is a candidate from its start on. When "
    "several attempts fit (the same activity running for several photos at once), the one "
    "whose activity id contains the call's entity id is taken, if it is the only one. "
    "A call the API made (no run) is nested under the first event of the same API request "
    "(llm_calls.api_request_id equal to study_events.request_id), attached_by request. "
    "Otherwise the call stays at the top level with detail.unattached saying why."
)
CLOCK_NOTE: Final = (
    "at and recorded_at are the database clock. A step attempt's and a call's at is its row's "
    "time minus its measured duration (the worker measured the duration monotonically); the "
    "worker's own start is detail.worker_started_at; a start row's at is when it was written. "
    "Entries are ordered by at, then by the "
    "rows' own order; a step's calls follow it directly."
)

GAPS: Final = {
    "step_open": "A step was started and no end is recorded for it: it is running now, or "
    "the worker stopped mid-attempt.",
    "step_end_not_recorded": "activity_results says the step ended and the timeline has no "
    "end row for it: its duration and outcome are not on the trace.",
    "step_start_not_recorded": "A step attempt, or a gather's or capture's step, has an end "
    "row and no start row, where the others recorded their starts: the start's write failed.",
    "step_attempt_missing": "A later attempt of a step is recorded and an earlier one is "
    "not: that attempt ended without a row (the worker stopped, or the row's write failed).",
    "step_without_timing": "A step attempt's end row has no start or no duration.",
    "run_open": "A run has no end: it is in progress, or it ended without run.ended.",
    "run_record_mismatch": "The runs table and the run events disagree: a run with no "
    "run.started event, or an event naming a run the table does not hold.",
    "run_version_unknown": "The run's workflow version was not recorded.",
    "stage_without_steps": "The study entered a processing stage and no step attempt began "
    "while it was there.",
    "call_unattached": "A paid call belongs to no recorded step attempt.",
    "call_attempts_not_recorded": "A model call was recorded as one row for the whole call "
    "(before EVAL_REPORT 168, or with LLM_LEDGER_ATTEMPTS off): an attempt of it that was "
    "retried, sent to the other host, or failed without the provider reporting usage wrote "
    "no row, so whether it had any cannot be seen.",
    "call_attempt_missing": "A model call's attempts are numbered from 1 and one number has "
    "no row: that attempt's write failed or its worker stopped while writing it.",
    "call_final_missing": "A model call has attempts that were followed by another and no "
    "row for how it ended: it is in flight now, or its worker stopped, or the last row's "
    "write failed.",
    "call_attempts_inconsistent": "A model call's rows do not add up: two rows with the same "
    "attempt number, more than one final row, or an attempt numbered after the final one.",
    "call_payload_not_stored": "A paid call's row has no stored request or no stored "
    "response: what was sent or received cannot be read.",
    "files_not_checked": "The stored files the trace names were not opened: whether they "
    "exist and still match their recorded sha256 is unknown.",
    "file_missing": "A stored file the trace names is not in storage.",
    "file_hash_mismatch": "A stored file's bytes no longer match the sha256 recorded when "
    "it was written.",
    "file_unreadable": "A stored file could not be read.",
    "files_purged": "The retention purge deleted the study's uploads and call payloads: "
    "they cannot be read again.",
    "event_seq_hole": "Between two of the study's events, seq values belong to no row of "
    "any study: a write that rolled back, or a deleted row (the table cannot tell which).",
    "event_out_of_order": "A row committed after a row with a higher seq (or, for a call, a "
    "later recorded time) had already been read, so a reader that pages by that order alone "
    "would never see it. Found by --follow's re-read, which reads it and shows it (EVAL_REPORT "
    "167).",
    "event_without_actor": "An event is attributed to a person and names no user.",
    "action_without_request_id": "An engineer's action carries no request id: the API "
    "request that caused it cannot be found from the row.",
    "step_without_request_id": "A step attempt names no request and does not say that no "
    "request caused it (origin system): written before the request id was carried, or its "
    "request's id was lost on the way.",
    "call_without_request_id": "A paid call names no request and its step does not say that "
    "no request caused it: the request that caused it cannot be found from the row.",
    "call_without_user": "A paid call the API made, or one caused by a request, names no user.",
    "run_origin_unknown": "A run's start does not say what started it (an API request, or "
    "the system): written before the origin was recorded.",
    "row_without_event": "A row has no timeline event that stands for it.",
    "event_row_missing": "An event names a row its table does not hold.",
    "gather_open": "A gather of the public records has not finished.",
    "capture_open": "A capture of the property has not finished.",
    "worker_steps_not_recorded": "A gather or capture that started has no step rows: it ran "
    "before its worker recorded steps (EVAL_REPORT 167), or every step row's write failed, so "
    "what it did in between and how long each part took is not on the trace.",
    "picture_not_saved": "A step's picture was not kept (EVAL_REPORT 170): it could not be "
    "drawn, what it is drawn on was not there, or the storage refused it. The row says which "
    "(its code) and why.",
    "quiet_range": "Nothing was recorded for a long time while the workflow should have "
    "been working.",
}
PROBLEMS: Final = {
    "study_failed": "The study is in the failed state.",
    "study_stalled": "The study stalled.",
    "run_not_completed": "A run ended with an outcome other than completed.",
    "stage_failed": "A stage failed.",
    "step_failed": "A step attempt failed.",
    "step_cancelled": "A step attempt was cancelled.",
    "call_failed": "A paid call ended in an error.",
    "corrections_refused": "A rejection's corrections were refused.",
    "gather_failed": "A gather of the public records failed.",
    "gather_source_failed": "One public source of a gather failed.",
    "capture_failed": "A capture of the property failed.",
    "capture_part_failed": "A part of a capture did not work.",
    "client_error": "A user hit an error in the browser on this study.",
    "alert": "An operator alert was raised for the study.",
}
NOT_CHECKED: Final = (
    "Whether any recorded value is right: the trace shows what was recorded, not whether a "
    "model's answer, a quantity or a dollar figure is correct.",
    "A model call none of whose rows could be written (the database refused every write "
    "while it ran, or its worker stopped before the first attempt's row): with no "
    "llm_calls row it leaves nothing to count. Since EVAL_REPORT 168 every attempt of a "
    "model call writes its row as it ends, and a call whose rows do not run 1 to n with one "
    "final row is listed under gaps; a call recorded before is listed there too "
    "(call_attempts_not_recorded).",
    "The attempts inside an external paid step (a document analysis, a localization): the "
    "document analysis client's own retries and the localizer's polling and retries are one "
    "row for the step, and a document analysis that failed with a 429, a 5xx or a timeout "
    "writes no row.",
    "What the firm's users read: opening a screen or downloading a file is not recorded "
    "(an operator opening a firm's file or this trace is).",
    "The API's request log, the workers' log lines and Temporal's own history (timeouts, "
    "signals, retries Temporal scheduled): only the database rows and, when asked, the "
    "stored files are read.",
    "That a stored request is what was sent: a matching sha256 proves the stored bytes are "
    "unchanged since they were written, not that they are what the provider received.",
    "The firm's own history (org_events: invitations, roles, the report profile) and the "
    "gate drafts (work in progress, overwritten on every save).",
    "The rows of each revision's outputs (rooms, components, assets): their changes appear "
    "as events, the rows themselves are not listed or compared.",
    "The individual steps of a gather or a capture written before EVAL_REPORT 167: their "
    "workers recorded no step events then (each such gather or capture is listed under gaps).",
    "An attempt written before EVAL_REPORT 167 that started and never ended in attempt 2 or "
    "later: activity_results keeps one row a step and a retry does not reset it. Since 167 "
    "every attempt writes its activity.started row before it runs; an attempt killed before "
    "that row was written leaves nothing.",
    "Whether every measuring step that should have left a picture did: only step_pictures "
    "rows are listed (EVAL_REPORT 170). A step from before then, one run with STEP_PICTURES "
    "off, or one whose row's own write failed leaves no row, so its absence cannot be seen "
    "here.",
)
KNOWN_LIMITS: Final = (
    "A request id is the API's X-Request-Id: the API makes one for each request unless the "
    "client sends its own (a valid one is kept, so a client that reuses an id joins two "
    "requests under it).",
    "A cancellation from Temporal's own UI or command line, and the cancel_study signal, name "
    "no request: what they cause reads origin system.",
    "A request's id reaches what it caused; what a request read is not recorded (only what it "
    "wrote or paid for).",
)


# --------------------------------------------------------------------------- small helpers


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _ms(delta: timedelta) -> int:
    return int(round(delta.total_seconds() * 1000))


def _str(value: Any) -> str | None:
    return None if value is None else str(value)


def _money(value: Decimal) -> str:
    return f"{value:.6f}"


def _detail(value: Any) -> dict[str, Any]:
    """An event's ``detail`` as a new dict (a non-object value is kept under ``value``)."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return dict(value)
    return {"value": value}


def _uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    if isinstance(value, str):
        try:
            return uuid.UUID(value)
        except ValueError:
            return None
    return None


def event_kind(event_type: str, actor_type: str) -> str:
    """The kind of an event's entry: every event has exactly one."""
    kind = _EVENT_KIND.get(event_type)
    if kind is not None:
        return kind
    for prefix, prefixed in _PREFIX_KIND:
        if event_type.startswith(prefix):
            return prefixed
    return _ACTOR_KIND.get(actor_type, KIND_SYSTEM)


def event_status(event: StudyEvent) -> str | None:
    if event.event_type == "run.ended":
        outcome = _detail(event.detail).get("outcome")
        if outcome == RUN_COMPLETED:
            return STATUS_OK
        if isinstance(outcome, str) and outcome.startswith("cancel"):
            return STATUS_CANCELLED
        return STATUS_ERROR
    if event.event_type.endswith(WORK_STEP_ENDED):
        return _WORK_OUTCOME_STATUS.get(str(_detail(event.detail).get("outcome")), STATUS_ERROR)
    return _EVENT_STATUS.get(event.event_type)


def is_work_step(event_type: str) -> bool:
    """A gather's or a capture's step row (``geo.step_*``, ``capture.step_*``, EVAL 167)."""
    return event_type.endswith((WORK_STEP_STARTED, WORK_STEP_ENDED)) and event_type.startswith(
        ("geo.", "capture.")
    )


def work_step_name(detail: Mapping[str, Any]) -> str:
    """A work step's entry name: the step, then what it read (``imagery history src 2019``)."""
    parts = [detail.get("step"), detail.get("view"), detail.get("source")]
    parts += [detail.get("year"), detail.get("label")]
    return " ".join(str(p) for p in parts if p not in (None, "")) or "step"


@dataclass(slots=True)
class _Sums:
    """What a group of calls adds up to."""

    model_calls: int = 0
    external_calls: int = 0
    call_errors: int = 0
    retried_attempts: int = 0
    cancelled_calls: int = 0
    developer_only_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    reasoning_output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    call_latency_ms: int = 0

    def add(self, call: LlmCall) -> None:
        if call.kind == "chat":
            self.model_calls += 1
        else:
            self.external_calls += 1
        if call.status == "error":
            self.call_errors += 1
        if call.status == "cancelled":
            self.cancelled_calls += 1
        if call.followed_by is not None:
            self.retried_attempts += 1
        if call.developer_only:
            self.developer_only_calls += 1
        self.input_tokens += call.input_tokens or 0
        self.output_tokens += call.output_tokens or 0
        self.cache_read_input_tokens += call.cache_read_input_tokens or 0
        self.cache_creation_input_tokens += call.cache_creation_input_tokens or 0
        self.reasoning_output_tokens += call.reasoning_output_tokens or 0
        self.cost_usd += call.cost_usd or Decimal(0)
        self.call_latency_ms += call.latency_ms or 0

    def json(self) -> dict[str, Any]:
        return {
            "model_calls": self.model_calls,
            "external_calls": self.external_calls,
            "call_errors": self.call_errors,
            "retried_attempts": self.retried_attempts,
            "cancelled_calls": self.cancelled_calls,
            "developer_only_calls": self.developer_only_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "reasoning_output_tokens": self.reasoning_output_tokens,
            "cost_usd": _money(self.cost_usd),
            "call_latency_ms": self.call_latency_ms,
        }


@dataclass(slots=True)
class _Steps:
    """What a group of step attempts adds up to."""

    steps: set[tuple[str | None, str | None]] = field(default_factory=set)
    attempts: int = 0
    failures: int = 0
    step_ms: int = 0
    step_ms_max: int = 0

    def add(self, entry: dict[str, Any]) -> None:
        if entry["status"] == STATUS_OPEN:
            return
        run = entry["run"] or {}
        self.steps.add((run.get("run_id"), (entry["step"] or {}).get("activity_id")))
        self.attempts += 1
        if entry["status"] in (STATUS_ERROR, STATUS_CANCELLED):
            self.failures += 1
        duration = entry["duration_ms"] or 0
        self.step_ms += duration
        self.step_ms_max = max(self.step_ms_max, duration)

    def json(self) -> dict[str, Any]:
        return {
            "steps": len(self.steps),
            "step_attempts": self.attempts,
            "step_failures": self.failures,
            "step_ms": self.step_ms,
            "step_ms_max": self.step_ms_max,
        }


class _Findings:
    """Gaps or problems, grouped by code, each item naming the entry and the reason."""

    def __init__(self, catalogue: Mapping[str, str]) -> None:
        self._catalogue = catalogue
        self._items: dict[str, list[tuple[dict[str, Any] | None, str, bool]]] = {}

    def add(
        self, code: str, entry: dict[str, Any] | None, reason: str, *, open: bool = True
    ) -> None:
        if code not in self._catalogue:  # pragma: no cover - a programming error
            raise KeyError(code)
        self._items.setdefault(code, []).append((entry, reason, open))

    def document(self) -> list[dict[str, Any]]:
        found = []
        for code in self._catalogue:  # the catalogue's order, so the list is stable
            items = self._items.get(code)
            if not items:
                continue
            listed = [
                {
                    "entry": None if entry is None else entry["seq"],
                    "name": None if entry is None else entry["name"],
                    "id": None if entry is None else entry["ids"].get("id"),
                    "open": is_open,
                    "reason": reason,
                }
                for entry, reason, is_open in items[:MAX_ITEMS_PER_CODE]
            ]
            found.append(
                {
                    "code": code,
                    "what": self._catalogue[code],
                    "count": len(items),
                    "open": sum(1 for _, _, is_open in items if is_open),
                    "items": listed,
                    "more": len(items) - len(listed),
                }
            )
        return found


def _open_count(findings: list[dict[str, Any]]) -> int:
    return sum(int(f["open"]) for f in findings)


# --------------------------------------------------------------------------- the builder


@dataclass(slots=True)
class _Attempt:
    """A step attempt a call can belong to."""

    entry: dict[str, Any]
    run_id: str | None  # Temporal's
    activity: str
    activity_id: str | None
    attempt: int | None
    start: datetime
    end: datetime | None  # None: open
    sums: _Sums = field(default_factory=_Sums)


class _Builder:
    def __init__(
        self,
        rows: TraceRows,
        files: Mapping[str, FileRead] | None,
        payload_ids: frozenset[str] | None,
        max_payload_bytes: int,
        quiet_ms: int,
    ) -> None:
        self.rows = rows
        self.files = files
        self.payload_ids = payload_ids
        self.max_payload_bytes = max_payload_bytes
        self.quiet_ms = quiet_ms
        self.study = rows.study
        self.org_id = str(rows.study.org_id)
        self.study_id = str(rows.study.id)
        self.exports_prefix = f"/studies/{rows.study.id}/exports/"
        self.runs_by_pk: dict[uuid.UUID, Run] = {r.id: r for r in rows.runs}
        self.runs_by_temporal: dict[str, Run] = {r.run_id: r for r in rows.runs}
        self.top: list[dict[str, Any]] = []
        self.attempts: list[_Attempt] = []
        self.event_entries: list[tuple[StudyEvent, dict[str, Any]]] = []
        self.starts: list[tuple[StudyEvent, dict[str, Any]]] = []
        self.visit_spans: list[tuple[datetime, datetime | None, str]] = []
        self.call_sums = _Sums()
        self.calls_by_stage: dict[str | None, _Sums] = {}
        self.calls_by_activity: dict[str | None, _Sums] = {}
        self.gaps = _Findings(GAPS)
        self.problems = _Findings(PROBLEMS)
        self.picture_sums: dict[str, Any] = {"saved": 0, "missing": 0, "bytes": 0, "by_source": {}}
        self.file_refs = 0
        self.file_entries = 0
        self.files_unopened = 0
        self.payloads = {
            "requested": payload_ids is not None,
            "included": 0,
            "truncated": 0,
            "omitted": 0,
            "missing": 0,
            "bytes": 0,
            "max_bytes_each": max_payload_bytes,
        }

    # ------------------------------------------------------------------ entries

    def actor(self, actor_type: str, user_id: uuid.UUID | None) -> dict[str, Any]:
        user: User | None = None if user_id is None else self.rows.users.get(user_id)
        display = None if user is None else (user.display_name or user.email)
        return {"type": actor_type, "user_id": _str(user_id), "display": display}

    def run_ref(self, run: Run | None, temporal_run_id: str | None = None) -> dict[str, Any] | None:
        if run is None and temporal_run_id is None:
            return None
        return {
            "id": None if run is None else str(run.id),
            "run_id": temporal_run_id if run is None else run.run_id,
        }

    def entry(
        self,
        *,
        at: datetime,
        recorded_at: datetime,
        order: tuple[Any, ...],
        kind: str,
        name: str,
        actor: dict[str, Any],
        ids: dict[str, Any],
        detail: dict[str, Any],
        stage: str | None = None,
        revision: int | None = None,
        run: dict[str, Any] | None = None,
        step: dict[str, Any] | None = None,
        duration_ms: int | None = None,
        status: str | None = None,
        code: str | None = None,
        request_id: str | None = None,
        org_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        return {
            "seq": 0,
            "parent_seq": None,
            "depth": 0,
            "at": _iso(at),
            "recorded_at": _iso(recorded_at),
            "kind": kind,
            "name": name,
            "actor": actor,
            # The row's own firm where it has one (study_events, llm_calls: migration 0044,
            # which a foreign key holds to the study's), else the study's.
            "org_id": self.org_id if org_id is None else str(org_id),
            "study_id": self.study_id,
            "stage": stage,
            "revision": revision,
            "run": run,
            "step": step,
            "duration_ms": duration_ms,
            "status": status,
            "code": code,
            "request_id": request_id,
            "ids": ids,
            "detail": detail,
            "_at": at,
            "_recorded": recorded_at,
            "_order": order,
            "_children": [],
        }

    def files_of(self, entry: dict[str, Any], refs: Iterable[FileRef]) -> None:
        """Put each file's reference and what reading it found on the entry, and record the
        gaps: missing, changed, unreadable."""
        listed = []
        for ref in refs:
            self.file_refs += 1
            item: dict[str, Any] = {"role": ref.role, "uri": ref.uri, "sha256": ref.sha256}
            read = None if self.files is None else self.files.get(ref.uri)
            if read is None:
                item["check"] = CHECK_NOT_CHECKED
                self.files_unopened += 1
            elif read.error is not None:
                item["check"] = CHECK_UNREADABLE
                item["error"] = read.error
                self.gaps.add(
                    "file_unreadable", entry, f"{ref.role} {ref.uri}: {read.error} on reading it"
                )
            elif not read.present:
                purged = self.study.purged_at is not None and self.exports_prefix not in ref.uri
                item["check"] = CHECK_PURGED if purged else CHECK_MISSING
                if not purged:
                    self.gaps.add("file_missing", entry, f"{ref.role} {ref.uri} is not in storage")
            else:
                item["bytes"] = read.size
                if ref.sha256 is None:
                    item["check"] = CHECK_NO_HASH
                elif read.sha256 == ref.sha256:
                    item["check"] = CHECK_OK
                else:
                    item["check"] = CHECK_MISMATCH
                    item["actual_sha256"] = read.sha256
                    self.gaps.add(
                        "file_hash_mismatch",
                        entry,
                        f"{ref.role} {ref.uri}: recorded sha256 {ref.sha256}, the stored bytes "
                        f"hash to {read.sha256}",
                    )
            wanted = (
                self.payload_ids is not None
                and ref.role in PAYLOAD_ROLES
                and ref.row_id in self.payload_ids
            )
            if wanted:
                item["payload"] = self.payload(read)
            listed.append(item)
        if listed:
            self.file_entries += 1
            entry["detail"]["files"] = listed

    def payload(self, read: FileRead | None) -> dict[str, Any]:
        """A call's stored request or response, inlined: parsed JSON when it is whole, the
        text that fits otherwise, and why when there is none."""
        if read is None or not read.present:
            self.payloads["missing"] += 1
            return {"included": False, "truncated": False, "reason": "the file was not read"}
        if read.content is None:
            self.payloads["omitted"] += 1
            return {
                "included": False,
                "truncated": True,
                "bytes": read.size,
                "reason": "the total payload cap was reached before this file",
            }
        size = read.size or 0
        truncated = len(read.content) < size
        self.payloads["included"] += 1
        self.payloads["bytes"] += len(read.content)
        text = read.content.decode("utf-8", errors="replace")
        content: Any = text
        if truncated:
            self.payloads["truncated"] += 1
        else:
            try:
                content = json.loads(text)
            except ValueError:
                content = text
        return {
            "included": True,
            "truncated": truncated,
            "bytes": size,
            "bytes_included": len(read.content),
            "content": content,
        }

    # ------------------------------------------------------------------ events

    def events(self) -> None:
        rows = self.rows
        documents = {d.id: d for d in rows.documents}
        reviews = {r.id: r for r in rows.reviews}
        corrections = {c.id: c for c in rows.corrections}
        signatures = {s.id: s for s in rows.signatures}
        client_errors = {c.id: c for c in rows.client_errors}
        gathers = {g.id: g for g in rows.gathers}
        captures = {c.id: c for c in rows.captures}
        stood_for: set[uuid.UUID] = set()
        work_events: dict[uuid.UUID, list[dict[str, Any]]] = {}

        for event in rows.events:
            detail = _detail(event.detail)
            if event.before is not None:
                detail.setdefault("before", event.before)
            if event.after is not None:
                detail.setdefault("after", event.after)
            kind = event_kind(event.event_type, event.actor_type)
            run = None if event.run_id is None else self.runs_by_temporal.get(event.run_id)
            ids: dict[str, Any] = {
                "source": "study_events",
                "id": str(event.id),
                "event_seq": event.seq,
            }
            if event.entity_type is not None:
                ids["entity_type"] = event.entity_type
            if event.entity_id is not None:
                ids["entity_id"] = str(event.entity_id)
            if event.workflow_id is not None:
                ids["workflow_id"] = event.workflow_id
            at = event.created_at
            step = None
            started = event.event_type == STEP_STARTED
            if kind == KIND_STEP:
                step = {
                    "activity": event.activity,
                    "activity_id": event.activity_id,
                    "attempt": event.attempt,
                }
                if event.duration_ms is not None and not started:
                    at = event.created_at - timedelta(milliseconds=event.duration_ms)
                if event.started_at is not None:
                    detail["worker_started_at"] = _iso(event.started_at)
            work_step = kind in (KIND_GATHER, KIND_CAPTURE) and is_work_step(event.event_type)
            name = event.event_type
            if kind == KIND_STEP:
                name = event.activity_id or event.activity or event.event_type
            elif work_step:
                name = work_step_name(detail)
                detail["event"] = event.event_type
                if event.duration_ms is not None and event.event_type.endswith(WORK_STEP_ENDED):
                    at = event.created_at - timedelta(milliseconds=event.duration_ms)
                if event.started_at is not None:
                    detail["worker_started_at"] = _iso(event.started_at)
                if event.attempt is not None:
                    step = {
                        "activity": event.activity,
                        "activity_id": event.activity_id,
                        "attempt": event.attempt,
                    }
            entry = self.entry(
                at=at,
                recorded_at=event.created_at,
                order=(0, event.seq),
                kind=kind,
                name=name,
                actor=self.actor(event.actor_type, event.actor_id),
                ids=ids,
                detail=detail,
                stage=None if event.stage is None else event.stage.value,
                revision=event.revision,
                run=self.run_ref(run, event.run_id),
                step=step,
                duration_ms=event.duration_ms,
                status=event_status(event),
                code=event.code,
                request_id=event.request_id,
                org_id=event.org_id,
            )
            entry["_event"] = event.event_type
            self.top.append(entry)
            self.event_entries.append((event, entry))
            if kind == KIND_STEP:
                detail["event"] = event.event_type
            if kind == KIND_STEP and started:
                # The attempt's start (EVAL_REPORT 167): its own entry, paired with its end
                # row in started_steps(); an attempt only while no end row is recorded.
                self.starts.append((event, entry))
            elif kind == KIND_STEP:
                self.attempts.append(
                    _Attempt(
                        entry=entry,
                        run_id=event.run_id,
                        activity=event.activity or "",
                        activity_id=event.activity_id,
                        attempt=event.attempt,
                        start=at,
                        end=event.created_at,
                    )
                )
            # The row an event stands for: its facts and its id go on the event's entry.
            entity = event.entity_id
            if event.event_type == "document.uploaded":
                document = None if entity is None else documents.get(entity)
                if document is not None:
                    stood_for.add(document.id)
                    ids["document_id"] = str(document.id)
                    detail["document"] = self.document_facts(document)
                    self.files_of(entry, self.document_files(document))
                else:
                    self.gaps.add("event_row_missing", entry, f"documents has no row {entity}")
            elif event.event_type == "review.decided":
                if entity is not None and entity in reviews:
                    stood_for.add(entity)
                    ids["review_id"] = str(entity)
                else:
                    self.gaps.add("event_row_missing", entry, f"reviews has no row {entity}")
            elif event.event_type == "correction.recorded":
                correction_id = _uuid(detail.get("correction_id"))
                if correction_id is not None and correction_id in corrections:
                    stood_for.add(correction_id)
                    ids["correction_id"] = str(correction_id)
                else:
                    self.gaps.add(
                        "event_row_missing", entry, f"corrections has no row {correction_id}"
                    )
            elif event.event_type == "report.signed":
                signature = None if entity is None else signatures.get(entity)
                if signature is not None:
                    stood_for.add(signature.id)
                    ids["signature_id"] = str(signature.id)
                    detail["signature"] = self.signature_facts(signature)
                    self.files_of(entry, [self.signature_file(signature)])
                else:
                    self.gaps.add(
                        "event_row_missing", entry, f"report_signatures has no row {entity}"
                    )
            elif event.event_type == "client.error":
                if entity is not None and entity in client_errors:
                    stood_for.add(entity)
                    ids["client_error_id"] = str(entity)
                else:
                    self.gaps.add("event_row_missing", entry, f"client_errors has no row {entity}")
            elif event.event_type == "export.written":
                self.files_of(entry, export_files(detail, str(event.id)))
            elif kind in (KIND_GATHER, KIND_CAPTURE):
                key = "gather_id" if kind == KIND_GATHER else "capture_id"
                work_id = entity or _uuid(detail.get(key))
                table: Mapping[uuid.UUID, Any] = gathers if kind == KIND_GATHER else captures
                if work_id is not None and work_id in table:
                    stood_for.add(work_id)
                    ids[key] = str(work_id)
                    work_events.setdefault(work_id, []).append(entry)
                elif work_id is not None:
                    name = "geo_gathers" if kind == KIND_GATHER else "property_captures"
                    self.gaps.add("event_row_missing", entry, f"{name} has no row {work_id}")
            elif event.event_type == "operator.document_accessed" and entity is not None:
                ids["document_id"] = str(entity)

        self.rows_without_events(stood_for)
        self.work(work_events)
        self.pictures()

    def document_facts(self, document: Any) -> dict[str, Any]:
        return {
            "kind": document.kind.value,
            "filename": document.filename,
            "content_type": document.content_type,
            "bytes": document.bytes,
            "sha256": document.sha256,
            "uri": document.gcs_uri,
            "uploaded_at": _iso(document.uploaded_at),
            "uploaded_by": _str(document.uploaded_by),
        }

    def document_files(self, document: Any) -> list[FileRef]:
        if document.uploaded_at is None:
            return []
        return [
            FileRef(document.gcs_uri, document.sha256, ROLE_UPLOAD, "documents", str(document.id))
        ]

    def signature_facts(self, signature: Any) -> dict[str, Any]:
        return {
            "revision": signature.revision,
            "signed_by": str(signature.signed_by),
            "signed_at": _iso(signature.signed_at),
            "statement_version": signature.statement_version,
            "export_sha256": signature.export_sha256,
            "reviewed_sha256": signature.reviewed_sha256,
            "pdf_uri": signature.pdf_uri,
            "pdf_sha256": signature.pdf_sha256,
        }

    def signature_file(self, signature: Any) -> FileRef:
        return FileRef(
            signature.pdf_uri,
            signature.pdf_sha256,
            ROLE_SIGNED_REPORT,
            "report_signatures",
            str(signature.id),
        )

    def pictures(self) -> None:
        """Each step picture (EVAL_REPORT 170): one entry a row, its file checked like every
        other file; a ``missing`` row is a gap with its code and reason. Only the rows are
        listed: nothing is inferred from what storage holds."""
        sums = self.picture_sums
        for picture in self.rows.pictures:
            work_key = {"lidar": "gather_id", "capture": "capture_id", "photo": "document_id"}
            ids: dict[str, Any] = {"source": "step_pictures", "id": str(picture.id)}
            if picture.work_id is not None:
                ids[work_key.get(picture.source, "work_id")] = str(picture.work_id)
            saved = picture.status == "saved"
            entry = self.entry(
                at=picture.created_at,
                recorded_at=picture.created_at,
                order=(3, picture.source, picture.position or 0, str(picture.id)),
                kind=KIND_PICTURE,
                name=f"picture.{picture.status}",
                actor=self.actor("system", None),
                ids=ids,
                detail={
                    "picture": {
                        "source": picture.source,
                        "step": picture.step,
                        "label": picture.label,
                        "position": picture.position,
                        "status": picture.status,
                        "uri": picture.uri,
                        "sha256": picture.sha256,
                        "bytes": picture.bytes,
                        "content_type": picture.content_type,
                        "width": picture.width,
                        "height": picture.height,
                        "what": dict(picture.detail or {}),
                    }
                },
                revision=picture.revision,
                status=STATUS_OK if saved else STATUS_ERROR,
                code=picture.code,
            )
            self.top.append(entry)
            by_source = sums["by_source"].setdefault(
                picture.source, {"saved": 0, "missing": 0, "bytes": 0}
            )
            if saved:
                sums["saved"] += 1
                sums["bytes"] += picture.bytes or 0
                by_source["saved"] += 1
                by_source["bytes"] += picture.bytes or 0
                self.files_of(
                    entry,
                    [
                        FileRef(
                            picture.uri or "",
                            picture.sha256,
                            f"{ROLE_PICTURE}:{picture.source}:{picture.step}",
                            "step_pictures",
                            str(picture.id),
                        )
                    ],
                )
            else:
                sums["missing"] += 1
                by_source["missing"] += 1
                why = (picture.detail or {}).get("why")
                self.gaps.add(
                    "picture_not_saved",
                    entry,
                    f"{picture.source} {picture.step} {picture.label}: {picture.code}"
                    + (f": {why}" if why else ""),
                )

    def work_facts(self, row: Any) -> dict[str, Any]:
        """A gather's or a capture's own row. Never the point it was taken around."""
        facts = {
            "status": row.status,
            "code": row.code,
            "reason": row.reason,
            "pin_version": row.pin_version,
            "workflow_id": row.workflow_id,
            "requested_at": _iso(row.created_at),
            "requested_by": _str(row.requested_by),
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
        }
        if hasattr(row, "sources"):
            facts["sources"] = list(row.sources or [])
        else:
            facts["views"] = row.views
            facts["notes"] = row.notes
            facts["resume_at"] = _iso(row.resume_at)
        return facts

    def work(self, work_events: dict[uuid.UUID, list[dict[str, Any]]]) -> None:
        """Each gather and capture: its row's facts on the entry that ended it (else on its
        last entry), and what is open, failed or not recorded about it."""
        for table, kind, rows in (
            ("geo_gathers", KIND_GATHER, self.rows.gathers),
            ("property_captures", KIND_CAPTURE, self.rows.captures),
        ):
            word = "gather" if kind == KIND_GATHER else "capture"
            for row in rows:
                entries = work_events.get(row.id)
                if not entries:
                    carrier = self.entry(
                        at=row.created_at,
                        recorded_at=row.created_at,
                        order=(2, str(row.id)),
                        kind=kind,
                        name=f"{table}.row",
                        actor=self.actor(
                            "system" if row.requested_by is None else "engineer",
                            row.requested_by,
                        ),
                        ids={"source": table, "id": str(row.id), f"{word}_id": str(row.id)},
                        detail={},
                        status=ROW_STATUS.get(row.status),
                        code=row.code,
                    )
                    self.top.append(carrier)
                    self.gaps.add(
                        "row_without_event", carrier, f"{table} row {row.id} has no {word} event"
                    )
                else:
                    ended = [e for e in entries if e["_event"] in _TERMINAL]
                    plain = [e for e in entries if not is_work_step(e["_event"])]
                    carrier = (ended or plain or entries)[-1]
                carrier["detail"][word] = self.work_facts(row)
                if row.started_at is not None and row.finished_at is not None:
                    carrier["duration_ms"] = _ms(row.finished_at - row.started_at)
                if ROW_STATUS.get(row.status) == STATUS_OPEN:
                    event_type = carrier.get("_event", "")
                    if event_type not in _TERMINAL and not is_work_step(event_type):
                        carrier["status"] = STATUS_OPEN
                    self.gaps.add(
                        f"{word}_open",
                        carrier,
                        f"{word} {row.id} is {row.status} since "
                        f"{_iso(row.started_at or row.created_at)}",
                    )
                elif row.status == "failed":
                    self.problems.add(
                        f"{word}_failed",
                        carrier,
                        f"{word} {row.id} failed"
                        + (f" with {row.code}" if row.code else "")
                        + (f": {row.reason}" if row.reason else ""),
                    )
                for source in getattr(row, "sources", None) or []:
                    if isinstance(source, dict) and source.get("status") == "failed":
                        self.problems.add(
                            "gather_source_failed",
                            carrier,
                            f"source {source.get('source')} ({source.get('kind')}) failed"
                            + (f" with {source.get('code')}" if source.get("code") else ""),
                        )
                stepped = any(is_work_step(e["_event"]) for e in entries or [])
                never_started = row.status == "queued" and row.started_at is None
                if not stepped and not never_started:
                    # Written before the workers recorded their steps (EVAL_REPORT 167), or
                    # every step row's write failed: still reported, never assumed.
                    self.gaps.add(
                        "worker_steps_not_recorded",
                        carrier,
                        f"{word} {row.id}: no step events between its start and its end",
                    )
                if stepped:
                    own = [e for e in entries or [] if is_work_step(e["_event"])]
                    self.work_steps(word, row, own)

    def work_steps(self, word: str, row: Any, entries: list[dict[str, Any]]) -> None:
        """A gather's or capture's step rows, paired by ``detail.step_id`` (EVAL_REPORT 167): a
        start with no end is ``step_open`` (the worker stopped in it, or it is running now);
        an end with no start is ``step_start_not_recorded``; an attempt that ended in an error
        or was cancelled is a problem, resolved when a later attempt of the work ended ok."""
        starts: dict[str, dict[str, Any]] = {}
        ends: dict[str, dict[str, Any]] = {}
        for entry in entries:
            step_id = entry["detail"].get("step_id")
            if not isinstance(step_id, str):
                continue
            ended = entry["_event"].endswith(WORK_STEP_ENDED)
            (ends if ended else starts)[step_id] = entry
        for step_id, start in starts.items():
            end = ends.get(step_id)
            if end is not None:
                start["ids"]["end_id"] = end["ids"]["id"]
                end["ids"]["start_id"] = start["ids"]["id"]
                continue
            start["status"] = STATUS_OPEN
            attempt = (start["step"] or {}).get("attempt")
            age = _ms(self.rows.read_at - start["_recorded"])
            self.gaps.add(
                "step_open",
                start,
                f"{word} {row.id}: step {start['name']}"
                + ("" if attempt is None else f" (attempt {attempt})")
                + f" was started at {start['recorded_at']} and has no end row {age} ms later"
                + (
                    ""
                    if ROW_STATUS.get(row.status) == STATUS_OPEN
                    else f"; the {word} is {row.status}"
                ),
            )
        for step_id, end in ends.items():
            if step_id not in starts:
                self.gaps.add(
                    "step_start_not_recorded",
                    end,
                    f"{word} {row.id}: step {end['name']} has an end row and no start row",
                )
        attempts = [e for e in ends.values() if e["detail"].get("level") == WORK_ATTEMPT]
        for end in attempts:
            # An exception ended the attempt (``error``) or it was cancelled. An attempt that
            # returned a failed gather or capture is not one: the row's own failure says that
            # (gather_failed, capture_failed), once.
            if end["detail"].get("outcome") not in (STATUS_ERROR, STATUS_CANCELLED):
                continue
            # A later attempt of the same activity: the fail activity that marks a gather
            # failed ends ok too, and resolves nothing.
            later_ok = [
                e
                for e in attempts
                if e["status"] == STATUS_OK
                and e["_recorded"] > end["_recorded"]
                and e["name"] == end["name"]
                and (e["step"] or {}).get("activity_id") == (end["step"] or {}).get("activity_id")
            ]
            attempt = (end["step"] or {}).get("attempt")
            self.problems.add(
                "step_failed" if end["status"] == STATUS_ERROR else "step_cancelled",
                end,
                f"{word} {row.id}: {end['name']} attempt {attempt} "
                + ("ended " + str(end["detail"].get("outcome")))
                + (f" with {end['code']}" if end["code"] else "")
                + ("; a later attempt ended ok" if later_ok else "; no later attempt ended ok"),
                open=not later_ok,
            )

    def rows_without_events(self, stood_for: set[uuid.UUID]) -> None:
        rows = self.rows
        for document in rows.documents:
            if document.id in stood_for:
                continue
            confirmed = document.uploaded_at is not None
            entry = self.entry(
                at=document.uploaded_at or document.created_at,
                recorded_at=document.created_at,
                order=(2, str(document.id)),
                kind=KIND_INPUT,
                name="documents.row",
                actor=self.actor("engineer", document.uploaded_by),
                ids={
                    "source": "documents",
                    "id": str(document.id),
                    "document_id": str(document.id),
                },
                detail={"document": self.document_facts(document), "confirmed": confirmed},
                status=None if confirmed else STATUS_OPEN,
            )
            self.top.append(entry)
            self.files_of(entry, self.document_files(document))
            if confirmed:
                self.gaps.add(
                    "row_without_event",
                    entry,
                    f"documents row {document.id} is confirmed and has no document.uploaded event",
                )
        for review in rows.reviews:
            if review.id in stood_for:
                continue
            entry = self.entry(
                at=review.created_at,
                recorded_at=review.created_at,
                order=(2, str(review.id)),
                kind=KIND_USER_ACTION,
                name="reviews.row",
                actor=self.actor("engineer", review.reviewer_id),
                ids={"source": "reviews", "id": str(review.id), "review_id": str(review.id)},
                detail={"decision": review.decision.value, "comment": review.comment},
                stage=review.stage.value,
                revision=review.revision,
            )
            self.top.append(entry)
            self.gaps.add(
                "row_without_event", entry, f"reviews row {review.id} has no review.decided event"
            )
        for correction in rows.corrections:
            if correction.id in stood_for:
                continue
            entry = self.entry(
                at=correction.created_at,
                recorded_at=correction.created_at,
                order=(2, str(correction.id)),
                kind=KIND_USER_ACTION,
                name="corrections.row",
                actor=self.actor("engineer", correction.reviewer_id),
                ids={
                    "source": "corrections",
                    "id": str(correction.id),
                    "correction_id": str(correction.id),
                    "entity_type": correction.entity_type,
                    "entity_id": str(correction.entity_id),
                },
                detail={
                    "before": correction.before,
                    "after": correction.after,
                    "reason": correction.reason,
                },
                revision=correction.revision,
            )
            self.top.append(entry)
            self.gaps.add(
                "row_without_event",
                entry,
                f"corrections row {correction.id} has no correction.recorded event",
            )
        for signature in rows.signatures:
            if signature.id in stood_for:
                continue
            entry = self.entry(
                at=signature.signed_at,
                recorded_at=signature.created_at,
                order=(2, str(signature.id)),
                kind=KIND_SIGNATURE,
                name="report_signatures.row",
                actor=self.actor("engineer", signature.signed_by),
                ids={
                    "source": "report_signatures",
                    "id": str(signature.id),
                    "signature_id": str(signature.id),
                },
                detail={"signature": self.signature_facts(signature)},
                revision=signature.revision,
            )
            self.top.append(entry)
            self.files_of(entry, [self.signature_file(signature)])
            self.gaps.add(
                "row_without_event",
                entry,
                f"report_signatures row {signature.id} has no report.signed event",
            )
        for error in rows.client_errors:
            if error.id in stood_for:
                continue
            entry = self.entry(
                at=error.created_at,
                recorded_at=error.created_at,
                order=(2, str(error.id)),
                kind=KIND_CLIENT_ERROR,
                name=f"client_errors.{error.kind}",
                actor=self.actor("engineer", error.user_id),
                ids={
                    "source": "client_errors",
                    "id": str(error.id),
                    "client_error_id": str(error.id),
                },
                detail={
                    "kind": error.kind,
                    "error_type": error.error_type,
                    "message": error.message,
                    "route": error.route,
                    "screen": error.screen,
                    "http_status": error.http_status,
                    "failed_request_id": error.request_id,
                    "occurred_at": _iso(error.occurred_at),
                    "build_sha": error.build_sha,
                    "web_version": error.web_version,
                },
                stage=error.stage,
                revision=error.revision,
                status=STATUS_ERROR,
                code=error.code,
            )
            self.top.append(entry)
            self.gaps.add(
                "row_without_event",
                entry,
                f"client_errors row {error.id} has no client.error event",
            )
        for alert in rows.alerts:
            payload = alert.payload if isinstance(alert.payload, dict) else {}
            code = payload.get("code")
            entry = self.entry(
                at=alert.created_at,
                recorded_at=alert.created_at,
                order=(2, str(alert.id)),
                kind=KIND_ALERT,
                name=f"alert.{alert.kind}",
                actor=self.actor("system", None),
                ids={
                    "source": "alerts",
                    "id": str(alert.id),
                    "alert_id": str(alert.id),
                    "outbox_id": str(alert.outbox_id),
                },
                detail={"key": alert.key, "service": alert.service, "payload": payload},
                status=STATUS_ERROR,
                code=code if isinstance(code, str) else None,
            )
            self.top.append(entry)
            still = alert.kind != "study_failed" or self.study.status.value == "failed"
            self.problems.add(
                "alert",
                entry,
                f"alert {alert.kind} ({alert.key})"
                + ("" if still else "; the study is no longer failed"),
                open=still,
            )

    # ------------------------------------------------------------------ steps and runs

    def started_steps(self) -> None:
        """Each ``activity.started`` row against the end rows (EVAL_REPORT 167): a start with
        no end row is an open attempt (``step_open``, naming its attempt number); an end row
        with no start, in a run whose attempts record their starts, is
        ``step_start_not_recorded``. A start and its end name each other's row."""
        ends = {(a.run_id, a.activity_id, a.attempt): a for a in self.attempts if a.end is not None}
        with_starts = {event.run_id for event, _ in self.starts}
        paired: set[tuple[str | None, str | None, int | None]] = set()
        for event, entry in self.starts:
            key = (event.run_id, event.activity_id, event.attempt)
            ended = ends.get(key)
            if ended is not None:
                paired.add(key)
                entry["ids"]["end_id"] = ended.entry["ids"]["id"]
                ended.entry["ids"]["start_id"] = entry["ids"]["id"]
                continue
            entry["status"] = STATUS_OPEN
            self.attempts.append(
                _Attempt(
                    entry=entry,
                    run_id=event.run_id,
                    activity=event.activity or "",
                    activity_id=event.activity_id,
                    attempt=event.attempt,
                    start=event.created_at,
                    end=None,
                )
            )
            later = sorted(
                a.attempt
                for k, a in ends.items()
                if k[:2] == key[:2] and a.attempt is not None and (event.attempt or 0) < a.attempt
            )
            age = _ms(self.rows.read_at - event.created_at)
            self.gaps.add(
                "step_open",
                entry,
                f"{entry['name']} attempt {event.attempt} was started at "
                f"{_iso(event.created_at)} and has no end row {age} ms later"
                + (f" (attempt {later[0]} ended after it)" if later else ""),
            )
        for key, attempt in ends.items():
            if key not in paired and attempt.run_id in with_starts:
                self.gaps.add(
                    "step_start_not_recorded",
                    attempt.entry,
                    f"{attempt.entry['name']} attempt {attempt.attempt} has an end row and no "
                    "activity.started row, in a run whose other attempts have one",
                )

    def open_steps(self) -> None:
        """``activity_results`` against the end rows: a step that was started and has no end
        row becomes an entry of its own; an ended one with no end row is a gap."""
        ended: dict[tuple[str | None, str | None], list[_Attempt]] = {}
        started_open: set[tuple[str | None, str | None]] = set()
        for attempt in self.attempts:
            if attempt.end is None:
                started_open.add((attempt.run_id, attempt.activity_id))
            else:
                ended.setdefault((attempt.run_id, attempt.activity_id), []).append(attempt)
        for result in self.rows.activity_results:
            run = self.runs_by_pk.get(result.run_id)
            activity_id: str | None = None
            if run is not None:
                prefix = f"{run.workflow_id}:{run.run_id}:"
                if result.idempotency_key.startswith(prefix):
                    activity_id = result.idempotency_key[len(prefix) :]
            known = ended.get((None if run is None else run.run_id, activity_id), [])
            statuses = {a.entry["status"] for a in known}
            if result.status == COMPLETED and STATUS_OK in statuses:
                continue
            if result.status == FAILED and statuses & {STATUS_ERROR, STATUS_CANCELLED}:
                continue
            if (
                result.status == RUNNING
                and (
                    None if run is None else run.run_id,
                    activity_id,
                )
                in started_open
            ):
                # An attempt's own start row with no end already says it (started_steps).
                continue
            if result.status == RUNNING and known:
                # The latest attempt has its end row. A cancelled attempt leaves the row
                # ``running`` for good (run_once re-raises the cancellation and records
                # nothing), so the row alone does not say that anything is still running;
                # the cancellation or failure is in ``problems``, open until a later attempt
                # completes.
                continue
            age = _ms(self.rows.read_at - result.created_at)
            entry = self.entry(
                at=result.created_at,
                recorded_at=result.created_at,
                order=(1, str(result.id)),
                kind=KIND_STEP,
                name=activity_id or result.activity,
                actor=self.actor("system", None),
                ids={
                    "source": "activity_results",
                    "id": str(result.id),
                    "idempotency_key": result.idempotency_key,
                },
                detail={
                    "result_status": result.status,
                    "error": result.error,
                    "output_ref": result.output_ref,
                    "updated_at": _iso(result.updated_at),
                    "age_ms": age,
                },
                run=self.run_ref(run),
                step={"activity": result.activity, "activity_id": activity_id, "attempt": None},
                status=STATUS_OPEN if result.status == RUNNING else None,
            )
            self.top.append(entry)
            if result.status == RUNNING:
                self.attempts.append(
                    _Attempt(
                        entry=entry,
                        run_id=None if run is None else run.run_id,
                        activity=result.activity,
                        activity_id=activity_id,
                        attempt=None,
                        start=result.created_at,
                        end=None,
                    )
                )
                self.gaps.add(
                    "step_open",
                    entry,
                    f"{activity_id or result.activity} was started at "
                    f"{_iso(result.created_at)} and has no end row {age} ms later"
                    + (f" (its recorded attempts: {len(known)}, none completed)" if known else ""),
                )
            else:
                self.gaps.add(
                    "step_end_not_recorded",
                    entry,
                    f"activity_results says {activity_id or result.activity} is "
                    f"{result.status}; the timeline has no such end row",
                )

    def steps(self) -> None:
        """Failures, missing attempts and missing timings among the recorded attempts."""
        by_step: dict[tuple[str | None, str | None], list[tuple[_Attempt, datetime]]] = {}
        # Every attempt number recorded for a step: ended, or started with no end (167).
        seen: dict[tuple[str | None, str | None], set[int]] = {}
        for attempt in self.attempts:
            key = (attempt.run_id, attempt.activity_id)
            if attempt.attempt is not None:
                seen.setdefault(key, set()).add(attempt.attempt)
            if attempt.end is not None:
                by_step.setdefault(key, []).append((attempt, attempt.end))
        for key, ended in by_step.items():
            attempts = [a for a, _ in ended]
            numbers = sorted(seen.get(key, set()))
            for attempt, end in ended:
                entry = attempt.entry
                if entry["duration_ms"] is None or "worker_started_at" not in entry["detail"]:
                    self.gaps.add(
                        "step_without_timing",
                        entry,
                        f"{entry['name']} attempt {attempt.attempt}: the end row has no "
                        "start or no duration",
                    )
                if entry["status"] not in (STATUS_ERROR, STATUS_CANCELLED):
                    continue
                later = [
                    a.attempt
                    for a, other_end in ended
                    if a.entry["status"] == STATUS_OK and other_end > end
                ]
                error = entry["detail"].get("error")
                self.problems.add(
                    "step_failed" if entry["status"] == STATUS_ERROR else "step_cancelled",
                    entry,
                    f"{entry['name']} attempt {attempt.attempt} "
                    + ("failed" if entry["status"] == STATUS_ERROR else "was cancelled")
                    + (f" with {entry['code']}" if entry["code"] else "")
                    + (f" ({error})" if error else "")
                    + (
                        f"; attempt {later[0]} completed"
                        if later
                        else "; no later attempt of this step completed"
                    ),
                    open=not later,
                )
            if numbers:
                first = attempts[0].entry
                for number in range(1, max(numbers)):
                    if number not in numbers:
                        self.gaps.add(
                            "step_attempt_missing",
                            first,
                            f"{first['name']}: attempt {max(numbers)} is recorded and attempt "
                            f"{number} is not",
                        )

    def runs(self) -> None:
        started: dict[str, dict[str, Any]] = {}
        ended: dict[str, dict[str, Any]] = {}
        for event, entry in self.event_entries:
            if event.event_type not in ("run.started", "run.ended") or event.run_id is None:
                continue
            (started if event.event_type == "run.started" else ended)[event.run_id] = entry
            if event.run_id not in self.runs_by_temporal:
                self.gaps.add(
                    "run_record_mismatch",
                    entry,
                    f"{event.event_type} names run {event.run_id}, which the runs table does "
                    "not hold",
                )
        last = self.rows.runs[-1] if self.rows.runs else None
        for run in self.rows.runs:
            anchor = started.get(run.run_id)
            if anchor is None:
                self.gaps.add(
                    "run_record_mismatch",
                    ended.get(run.run_id),
                    f"run {run.id} (Temporal run {run.run_id}) has no run.started event",
                )
            closing = ended.get(run.run_id)
            if run.ended_at is None or closing is None:
                self.gaps.add(
                    "run_open",
                    anchor,
                    f"run {run.id} (Temporal run {run.run_id}), started "
                    f"{_iso(run.started_at)}: "
                    + (
                        "the runs row has no ended_at"
                        if run.ended_at is None
                        else "the runs row has ended_at"
                    )
                    + (", and there is no run.ended event" if closing is None else ""),
                )
            if anchor is not None and anchor["detail"].get("origin") not in ORIGINS:
                self.gaps.add(
                    "run_origin_unknown",
                    anchor,
                    f"run {run.id}: run.started records no origin",
                )
            if run.workflow_version in UNKNOWN_VERSIONS:
                self.gaps.add(
                    "run_version_unknown",
                    anchor,
                    f"run {run.id}: workflow_version is {run.workflow_version!r}",
                )
            if run.outcome is not None and run.outcome != RUN_COMPLETED:
                self.problems.add(
                    "run_not_completed",
                    closing or anchor,
                    f"run {run.id} ended {run.outcome}"
                    + ("" if run is last else "; a later run followed"),
                    open=run is last,
                )

    # ------------------------------------------------------------------ calls

    def calls(self) -> None:
        by_run_activity: dict[tuple[str | None, str], list[_Attempt]] = {}
        for attempt in self.attempts:
            by_run_activity.setdefault((attempt.run_id, attempt.activity), []).append(attempt)
        # The first event of each API request, for a call the API made (no run).
        first_of_request: dict[str, dict[str, Any]] = {}
        for event, event_entry in self.event_entries:
            if event.request_id is not None:
                first_of_request.setdefault(event.request_id, event_entry)
        # The attempts of each logical call (EVAL_REPORT 168), and the ones that answered.
        by_call: dict[uuid.UUID, list[LlmCall]] = {}
        for call in self.rows.calls:
            if call.logical_call_id is not None:
                by_call.setdefault(call.logical_call_id, []).append(call)
        answered = {
            key: final.call_attempt
            for key, rows in by_call.items()
            for final in rows
            if final.followed_by is None and final.status == "ok"
        }
        entries: dict[uuid.UUID, dict[str, Any]] = {}
        for call in self.rows.calls:
            self.call_sums.add(call)
            self.calls_by_stage.setdefault(call.stage, _Sums()).add(call)
            self.calls_by_activity.setdefault(call.activity, _Sums()).add(call)
            measured = call.elapsed_ms if call.elapsed_ms is not None else call.latency_ms
            at = call.created_at - timedelta(milliseconds=measured or 0)
            run = None if call.run_id is None else self.runs_by_pk.get(call.run_id)
            ids: dict[str, Any] = {
                "source": "llm_calls",
                "id": str(call.id),
                "call_id": str(call.id),
            }
            if call.entity_type is not None:
                ids["entity_type"] = call.entity_type
            if call.entity_id is not None:
                ids["entity_id"] = str(call.entity_id)
            if call.logical_call_id is not None:
                ids["logical_call_id"] = str(call.logical_call_id)
            entry = self.entry(
                at=at,
                recorded_at=call.created_at,
                order=(3, call.created_at, str(call.id)),
                kind=KIND_MODEL_CALL if call.kind == "chat" else KIND_EXTERNAL_CALL,
                name=f"{call.kind} {call.requested_model or call.model}"
                + (f" attempt {call.call_attempt}" if (call.call_attempt or 1) > 1 else ""),
                # The engineer whose request caused it (migration 0044), else the system.
                actor=self.actor("system", None)
                if call.user_id is None
                else self.actor("engineer", call.user_id),
                ids=ids,
                detail=call_facts(call),
                stage=call.stage,
                revision=call.revision,
                run=self.run_ref(run)
                if run is not None or call.run_id is None
                else {"id": str(call.run_id), "run_id": None},
                step={
                    "activity": call.activity,
                    "activity_id": None,
                    "attempt": call.activity_attempt,
                },
                duration_ms=measured,
                status=CALL_STATUS.get(call.status, STATUS_ERROR),
                request_id=call.api_request_id,
                org_id=call.org_id,
            )
            entries[call.id] = entry
            refs = []
            if call.request_uri:
                refs.append(
                    FileRef(
                        call.request_uri,
                        call.request_sha256,
                        ROLE_REQUEST,
                        "llm_calls",
                        str(call.id),
                    )
                )
            if call.response_uri:
                refs.append(
                    FileRef(
                        call.response_uri,
                        call.response_sha256,
                        ROLE_RESPONSE,
                        "llm_calls",
                        str(call.id),
                    )
                )
            self.files_of(entry, refs)
            missing = [
                word
                for word, uri in (("request", call.request_uri), ("response", call.response_uri))
                if not uri
            ]
            if missing:
                self.gaps.add(
                    "call_payload_not_stored",
                    entry,
                    f"call {call.id} ({call.activity}): no stored {' or '.join(missing)}",
                )
            parent, how = self.attach(call, run, by_run_activity)
            request_event = (
                first_of_request.get(call.api_request_id)
                if parent is None and call.run_id is None and call.api_request_id is not None
                else None
            )
            self.call_cause_checks(call, entry, parent)
            if request_event is not None:
                entry["detail"]["attached_by"] = "request"
                request_event["_children"].append(entry)
            elif parent is None:
                if call.run_id is None and call.api_request_id is not None:
                    how += f"; no event of its request {call.api_request_id} is recorded"
                entry["detail"]["unattached"] = how
                self.top.append(entry)
                self.gaps.add("call_unattached", entry, f"call {call.id}: {how}")
            else:
                entry["detail"]["attached_by"] = how
                entry["step"]["activity_id"] = parent.activity_id
                if entry["step"]["attempt"] is None:
                    entry["step"]["attempt"] = parent.attempt
                parent.sums.add(call)
                parent.entry["_children"].append(entry)
            if call.status == "error":
                step_ok = parent is not None and parent.entry["status"] == STATUS_OK
                later = (
                    answered.get(call.logical_call_id)
                    if call.logical_call_id is not None and call.followed_by is not None
                    else None
                )
                resolved = step_ok or later is not None
                self.problems.add(
                    "call_failed",
                    entry,
                    f"call {call.id} ({call.activity}, {call.requested_model or call.model}) "
                    + (f"attempt {call.call_attempt} " if call.call_attempt else "")
                    + f"failed: {call.error or 'no error text recorded'}"
                    + (f"; then {call.followed_by}" if call.followed_by else "")
                    + (f"; attempt {later} of the call answered" if later is not None else "")
                    + ("; its step attempt completed" if step_ok and later is None else ""),
                    open=not resolved,
                )
        for attempt in self.attempts:
            sums = attempt.sums
            if sums.model_calls or sums.external_calls:
                attempt.entry["detail"]["calls"] = sums.json()
        self.attempt_checks(by_call, entries)

    def attempt_checks(
        self, by_call: dict[uuid.UUID, list[LlmCall]], entries: dict[uuid.UUID, dict[str, Any]]
    ) -> None:
        """Every attempt of a model call is on the ledger (EVAL_REPORT 168): the attempts of
        each logical call run 1 to n with one final row; a model call recorded as one row
        (before 168, or with LLM_LEDGER_ATTEMPTS off) cannot show its failed attempts."""
        for call in self.rows.calls:
            if call.kind == "chat" and call.logical_call_id is None:
                self.gaps.add(
                    "call_attempts_not_recorded",
                    entries[call.id],
                    f"call {call.id} ({call.activity}) was recorded as one row for the whole "
                    "call: its retried, fallen-back or failed attempts, if any, wrote no row",
                )
        for key, rows in by_call.items():
            rows = sorted(rows, key=lambda r: (r.call_attempt or 0, r.created_at, str(r.id)))
            first = entries[rows[0].id]
            numbers = [r.call_attempt or 0 for r in rows]
            finals = [r for r in rows if r.followed_by is None]
            what = f"call {key} ({rows[0].activity})"
            missing = sorted(set(range(1, max(numbers) + 1)) - set(numbers))
            for number in missing:
                self.gaps.add(
                    "call_attempt_missing",
                    first,
                    f"{what}: attempt {number} of {max(numbers)} has no row",
                )
            duplicated = sorted({n for n in numbers if numbers.count(n) > 1})
            if duplicated:
                self.gaps.add(
                    "call_attempts_inconsistent",
                    first,
                    f"{what}: attempt {', '.join(map(str, duplicated))} has more than one row",
                )
            if not finals:
                self.gaps.add(
                    "call_final_missing",
                    entries[rows[-1].id],
                    f"{what}: attempt {max(numbers)} was followed by a "
                    f"{rows[-1].followed_by} and no row says how the call ended",
                )
            elif len(finals) > 1:
                self.gaps.add(
                    "call_attempts_inconsistent",
                    first,
                    f"{what}: {len(finals)} rows each say they ended the call",
                )
            elif (finals[0].call_attempt or 0) != max(numbers):
                self.gaps.add(
                    "call_attempts_inconsistent",
                    entries[finals[0].id],
                    f"{what}: attempt {max(numbers)} comes after the attempt that ended the "
                    f"call ({finals[0].call_attempt})",
                )

    def call_cause_checks(
        self, call: LlmCall, entry: dict[str, Any], parent: _Attempt | None
    ) -> None:
        """A call names the request that caused it and its user (migration 0044), unless the
        step it belongs to says no request caused it (origin ``system``)."""
        system = parent is not None and parent.entry["detail"].get("origin") == ORIGIN_SYSTEM
        if call.api_request_id is None and not system:
            self.gaps.add(
                "call_without_request_id",
                entry,
                f"call {call.id} ({call.activity}) names no request",
            )
        if call.user_id is None and (call.run_id is None or call.api_request_id is not None):
            self.gaps.add(
                "call_without_user",
                entry,
                f"call {call.id} ({call.activity}) "
                + ("was made by the API" if call.run_id is None else "was caused by a request")
                + " and names no user",
            )

    def attach(
        self,
        call: LlmCall,
        run: Run | None,
        by_run_activity: dict[tuple[str | None, str], list[_Attempt]],
    ) -> tuple[_Attempt | None, str]:
        """The step attempt the call belongs to and how that was proved, or None and why not
        (:data:`MATCHING_RULE`)."""
        if call.run_id is None:
            return None, (
                "the call names no run: it was made outside a workflow step"
                + (f" ({call.activity})" if call.activity else "")
            )
        if run is None:
            return None, f"the call's run {call.run_id} is not one of the study's runs"
        if not call.activity:
            return None, "the call names no activity"
        fits = [
            a
            for a in by_run_activity.get((run.run_id, call.activity), [])
            if a.start <= call.created_at
            and (a.end is None or call.created_at <= a.end)
            and (
                a.end is None or call.activity_attempt is None or a.attempt == call.activity_attempt
            )
        ]
        if len(fits) == 1:
            return fits[0], "window"
        what = f"{call.activity} attempt {call.activity_attempt} in run {run.id}"
        if not fits:
            return None, f"no recorded attempt of {what} contains the call's time"
        if call.entity_id is not None:
            named = [a for a in fits if a.activity_id and str(call.entity_id) in a.activity_id]
            if len(named) == 1:
                return named[0], "entity"
            return None, (
                f"{len(fits)} attempts of {what} were running at the call's time and "
                f"{len(named)} of them name its entity"
            )
        return None, (
            f"{len(fits)} attempts of {what} were running at the call's time and the call "
            "names no entity"
        )

    # ------------------------------------------------------------------ order, stages

    def number(self) -> list[dict[str, Any]]:
        """The entries in trace order with ``seq``, ``parent_seq`` and ``depth`` set: by
        ``at``, then by the rows' own order; a step's calls directly after it."""
        ordered: list[dict[str, Any]] = []
        for entry in sorted(self.top, key=lambda e: (e["_at"], e["_order"])):
            ordered.append(entry)
            for child in sorted(entry["_children"], key=lambda e: (e["_at"], e["_order"])):
                child["depth"] = 1
                child["_parent"] = entry
                ordered.append(child)
        for position, entry in enumerate(ordered, start=1):
            entry["seq"] = position
        for entry in ordered:
            parent = entry.get("_parent")
            if parent is not None:
                entry["parent_seq"] = parent["seq"]
                entry["ids"]["parent_id"] = parent["ids"]["id"]
        return ordered

    def stages(self) -> list[dict[str, Any]]:
        """Each stage visit on its ``stage.entered`` entry, the steps that began in it, and a
        processing stage nothing began in."""
        visits = timeline.stages(self.rows.events)
        entered = [
            entry
            for event, entry in self.event_entries
            if event.event_type == "stage.entered" and event.stage is not None
        ]
        lines: dict[str, dict[str, Any]] = {}
        step_groups: dict[str, _Steps] = {}
        for visit, entry in zip(visits, entered, strict=True):
            began = [
                a
                for a in self.attempts
                if a.start >= visit.entered_at
                and (visit.left_at is None or a.start < visit.left_at)
            ]
            entry["duration_ms"] = visit.duration_ms
            entry["detail"]["visit"] = {
                "left_at": _iso(visit.left_at),
                "gate_opened_at": _iso(visit.gate_opened_at),
                "decided_at": _iso(visit.decided_at),
                "decision": visit.decision,
                "review_wait_ms": visit.review_wait_ms,
                "step_attempts": len(began),
            }
            self.visit_spans.append((visit.entered_at, visit.left_at, visit.stage))
            line = lines.setdefault(
                visit.stage, {"stage": visit.stage, "visits": 0, "time_ms": 0, "review_wait_ms": 0}
            )
            line["visits"] += 1
            line["time_ms"] += visit.duration_ms or 0
            line["review_wait_ms"] += visit.review_wait_ms or 0
            group = step_groups.setdefault(visit.stage, _Steps())
            for attempt in began:
                group.add(attempt.entry)
            if visit.stage in PROCESSING_STAGES and not began:
                self.gaps.add(
                    "stage_without_steps",
                    entry,
                    f"{visit.stage} (revision {visit.revision}) was entered at "
                    f"{_iso(visit.entered_at)} and "
                    + (
                        "is still the study's stage"
                        if visit.left_at is None
                        else f"left at {_iso(visit.left_at)}"
                    )
                    + "; no step attempt began in between",
                )
        names = list(lines)
        names += [s for s in self.calls_by_stage if s is not None and s not in lines]
        found = []
        for name in names:
            line = lines.get(name) or {
                "stage": name,
                "visits": 0,
                "time_ms": 0,
                "review_wait_ms": 0,
            }
            found.append(
                {
                    **line,
                    **step_groups.get(name, _Steps()).json(),
                    **self.calls_by_stage.get(name, _Sums()).json(),
                }
            )
        if None in self.calls_by_stage:
            found.append(
                {
                    "stage": None,
                    "visits": 0,
                    "time_ms": 0,
                    "review_wait_ms": 0,
                    **_Steps().json(),
                    **self.calls_by_stage[None].json(),
                }
            )
        return found

    def by_step(self) -> list[dict[str, Any]]:
        groups: dict[str | None, _Steps] = {}
        for attempt in self.attempts:
            groups.setdefault(attempt.activity or None, _Steps()).add(attempt.entry)
        names = list(groups) + [a for a in self.calls_by_activity if a not in groups]
        return [
            {
                "activity": name,
                **groups.get(name, _Steps()).json(),
                **self.calls_by_activity.get(name, _Sums()).json(),
            }
            for name in names
        ]

    # ------------------------------------------------------------------ whole-trace checks

    def events_checks(self) -> None:
        previous: tuple[StudyEvent, dict[str, Any]] | None = None
        holes = self.rows.seq_holes
        missing = set(holes.values)
        for event, entry in self.event_entries:
            if event.actor_type in ("engineer", "operator") and event.actor_id is None:
                self.gaps.add(
                    "event_without_actor",
                    entry,
                    f"{event.event_type} (event seq {event.seq}) is an {event.actor_type}'s "
                    "and names no user",
                )
            if event.actor_type == "engineer" and event.request_id is None:
                self.gaps.add(
                    "action_without_request_id",
                    entry,
                    f"{event.event_type} (event seq {event.seq}) has no request id",
                )
            if (
                entry["kind"] == KIND_STEP
                and event.request_id is None
                and _detail(event.detail).get("origin") != ORIGIN_SYSTEM
                # An attempt is said once: by its end row, or by its start while it has none.
                and (event.event_type != STEP_STARTED or entry["status"] == STATUS_OPEN)
            ):
                self.gaps.add(
                    "step_without_request_id",
                    entry,
                    f"{event.activity_id or event.activity} attempt {event.attempt} "
                    f"(event seq {event.seq}) names no request and no system origin",
                )
            # ``created_at`` is not compared with ``seq`` (EVAL_REPORT 167): it is when the
            # row's transaction began and ``seq`` when the row was inserted, so two healthy
            # writers disagree whenever one began first and inserted second.
            if previous is not None:
                before, before_entry = previous
                lost = sorted(s for s in missing if before.seq < s < event.seq)
                if lost:
                    self.gaps.add(
                        "event_seq_hole",
                        before_entry,
                        f"after event seq {before.seq}: seq "
                        + (str(lost[0]) if len(lost) == 1 else f"{lost[0]} to {lost[-1]}")
                        + f" ({len(lost)}) belong to no row of any study",
                    )
            previous = (event, entry)
        unlisted = holes.count - len(holes.values)
        if unlisted > 0:
            self.gaps.add(
                "event_seq_hole",
                None,
                f"{unlisted} more seq values in the study's range belong to no row "
                f"(only the first {len(holes.values)} are listed one by one)",
            )

    def late_rows(self, ordered: list[dict[str, Any]]) -> None:
        """Rows a later read found below what an earlier read had already read: they
        committed after a row with a higher ``seq`` was visible. The trace has them (the
        re-read counts, :meth:`StudyTraceRepository.refresh`); a reader paging by ``seq``
        alone would not. Said as resolved: nothing is missing from this trace."""
        entries = {(entry["ids"]["source"], str(entry["ids"]["id"])): entry for entry in ordered}
        for row in self.rows.late:
            what = f"event seq {row.seq}" if row.seq is not None else f"call {row.row_id}"
            self.gaps.add(
                "event_out_of_order",
                entries.get((row.table, row.row_id)),
                f"{what} became visible after {row.read_through} had been read: it "
                "committed after a later row; read again and shown",
                open=False,
            )

    def requests(self, ordered: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Every API request id on the trace and what it reached, in order of its first entry:
        the users it names, its events, its step attempts, its calls (with their cost), the
        runs it started and the entry ``seq`` values it spans (EVAL_REPORT 166)."""
        found: dict[str, dict[str, Any]] = {}
        for entry in ordered:
            request_id = entry["request_id"]
            if request_id is None:
                continue
            row = found.get(request_id)
            if row is None:
                row = found[request_id] = {
                    "request_id": request_id,
                    "user_ids": [],
                    "first_seq": entry["seq"],
                    "last_seq": entry["seq"],
                    "first_at": entry["at"],
                    "events": 0,
                    "steps": 0,
                    "calls": 0,
                    "cost_usd": Decimal(0),
                    "runs_started": [],
                }
            row["last_seq"] = entry["seq"]
            for user in (entry["actor"]["user_id"], entry["detail"].get("requested_by")):
                if isinstance(user, str) and user not in row["user_ids"]:
                    row["user_ids"].append(user)
            if entry["kind"] == KIND_STEP:
                # An attempt is counted once: its end row, or its start while it has none.
                if entry["detail"].get("event") != STEP_STARTED or entry["status"] == STATUS_OPEN:
                    row["steps"] += 1
            elif entry["kind"] in (KIND_MODEL_CALL, KIND_EXTERNAL_CALL):
                row["calls"] += 1
                row["cost_usd"] += Decimal(entry["detail"]["cost_usd"])
            else:
                row["events"] += 1
                if entry["name"] == "run.started" and entry["run"] is not None:
                    row["runs_started"].append(entry["run"]["id"])
        for row in found.values():
            row["cost_usd"] = _money(row["cost_usd"])
        return list(found.values())

    def quiet(self, ordered: list[dict[str, Any]]) -> None:
        """Silence longer than ``quiet_ms`` while the study was in a processing stage, and
        silence up to now while it is processing."""
        if not ordered:
            return

        def stage_at(moment: datetime) -> str | None:
            found = None
            for entered_at, left_at, stage in self.visit_spans:
                if entered_at <= moment and (left_at is None or moment < left_at):
                    found = stage
            return found

        def end_of(entry: dict[str, Any]) -> datetime:
            # Only a step attempt and a call are work that lasts: a stage visit's or a
            # gather's duration is a span other rows have to fill, not activity itself.
            began: datetime = entry["_at"]
            recorded: datetime = entry["_recorded"]
            if entry["kind"] in (KIND_STEP, KIND_MODEL_CALL, KIND_EXTERNAL_CALL):
                began += timedelta(milliseconds=entry["duration_ms"] or 0)
            return max(recorded, began)

        spans = sorted(
            ((e["_at"], end_of(e), e) for e in ordered if e["status"] != STATUS_OPEN),
            key=lambda span: span[0],
        )
        covered_to: datetime | None = None
        last: dict[str, Any] | None = None
        for start, end, entry in spans:
            if covered_to is not None and last is not None:
                silence = _ms(start - covered_to)
                stage = stage_at(covered_to)
                if silence > self.quiet_ms and stage in PROCESSING_STAGES:
                    self.gaps.add(
                        "quiet_range",
                        last,
                        f"nothing recorded for {silence} ms after {_iso(covered_to)} while "
                        f"the study was in {stage}",
                    )
            if covered_to is None or end > covered_to:
                covered_to, last = end, entry
        if (
            covered_to is not None
            and last is not None
            and self.study.status.value == STUDY_PROCESSING
        ):
            silence = _ms(self.rows.read_at - covered_to)
            if silence > self.quiet_ms:
                self.gaps.add(
                    "quiet_range",
                    last,
                    f"the study is processing and nothing has been recorded for {silence} ms "
                    f"(since {_iso(covered_to)})",
                )

    def study_checks(self, ordered: list[dict[str, Any]]) -> None:
        study = self.study
        last = ordered[-1] if ordered else None
        if study.status.value == "failed":
            self.problems.add(
                "study_failed",
                last,
                "the study is failed"
                + (f" with {study.failure_code}" if study.failure_code else "")
                + (f": {study.failure_reason}" if study.failure_reason else ""),
            )
        if study.status.value == "stalled":
            self.problems.add("study_stalled", last, "the study is stalled")
        moved = [
            event.seq
            for event, _ in self.event_entries
            if event.event_type in ("stage.failure_cleared", "stage.entered")
        ]
        last_move = max(moved, default=0)
        for event, entry in self.event_entries:
            if event.event_type == "stage.failed":
                resolved = last_move > event.seq
                self.problems.add(
                    "stage_failed",
                    entry,
                    f"{entry['stage']} failed"
                    + (f" with {event.code}" if event.code else "")
                    + ("; the study moved on afterwards" if resolved else ""),
                    open=not resolved,
                )
            elif event.event_type == "corrections.refused":
                self.problems.add(
                    "corrections_refused",
                    entry,
                    "a rejection's corrections were refused"
                    + (f" with {event.code}" if event.code else ""),
                )
            elif event.event_type == "capture.part_failed":
                self.problems.add(
                    "capture_part_failed",
                    entry,
                    f"capture part {_detail(event.detail).get('part')} did not work"
                    + (f" ({event.code})" if event.code else ""),
                )
            elif event.event_type == "client.error":
                self.problems.add(
                    "client_error",
                    entry,
                    f"a browser error on {_detail(event.detail).get('screen') or 'a screen'}"
                    + (f" ({event.code})" if event.code else ""),
                )
        for entry in ordered:
            if entry["ids"]["source"] == "client_errors":
                self.problems.add(
                    "client_error",
                    entry,
                    f"a {entry['detail']['kind']} record"
                    + (f" ({entry['code']})" if entry["code"] else ""),
                )
        if study.purged_at is not None:
            self.gaps.add(
                "files_purged",
                None,
                f"the study's files were purged at {_iso(study.purged_at)}: uploads and call "
                "payloads are gone; the exports were kept",
            )
        if self.files_unopened:
            self.gaps.add(
                "files_not_checked",
                None,
                f"{self.files_unopened} of the {self.file_refs} stored files the trace names "
                "were not opened; read the trace with the stored files verified",
            )

    # ------------------------------------------------------------------ the document

    def build(self) -> dict[str, Any]:
        self.events()
        self.started_steps()
        self.open_steps()
        self.steps()
        self.runs()
        self.calls()
        ordered = self.number()
        by_stage = self.stages()
        self.events_checks()
        self.late_rows(ordered)
        self.quiet(ordered)
        self.study_checks(ordered)

        steps = _Steps()
        for attempt in self.attempts:
            steps.add(attempt.entry)
        by_kind = {kind: 0 for kind in KINDS}
        by_name: dict[str, int] = {}
        for entry in ordered:
            by_kind[entry["kind"]] += 1
            if entry["ids"]["source"] == "study_events":
                name = entry["_event"]
                by_name[str(name)] = by_name.get(str(name), 0) + 1
        first = min((e["_at"] for e in ordered), default=None)
        final = max((e["_recorded"] for e in ordered), default=None)
        gaps = self.gaps.document()
        problems = self.problems.document()
        open_gaps, open_problems = _open_count(gaps), _open_count(problems)
        study = self.study
        creator = self.actor("engineer", study.created_by)
        requests = self.requests(ordered)
        for entry in ordered:
            for key in ("_at", "_recorded", "_order", "_children", "_parent", "_event"):
                entry.pop(key, None)
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": _iso(self.rows.read_at),
            "study": {
                "id": self.study_id,
                "name": study.property_name,
                "status": study.status.value,
                "stage": study.current_stage.value,
                "revision": study.revision,
                "created_at": _iso(study.created_at),
                "purged_at": _iso(study.purged_at),
                "failure_code": study.failure_code,
                "org": {
                    "id": self.org_id,
                    "name": None if self.rows.org is None else self.rows.org.name,
                },
                "created_by": {"user_id": creator["user_id"], "display": creator["display"]},
                "workflow_id": study.workflow_id,
                "runs": [
                    {
                        "id": str(run.id),
                        "run_id": run.run_id,
                        "workflow_id": run.workflow_id,
                        "workflow_version": run.workflow_version,
                        "input_revision": run.input_revision,
                        "started_at": _iso(run.started_at),
                        "ended_at": _iso(run.ended_at),
                        "outcome": run.outcome,
                    }
                    for run in self.rows.runs
                ],
            },
            "verdict": {
                "complete": open_gaps == 0,
                "healthy": open_problems == 0,
                "open_gaps": open_gaps,
                "open_problems": open_problems,
                "files_checked": self.files_unopened == 0,
                "summary": verdict_summary(open_gaps, open_problems),
            },
            "entries": ordered,
            "totals": {
                "study": {
                    "entries": len(ordered),
                    "events": len(self.rows.events),
                    "event_types": len({e.event_type for e in self.rows.events}),
                    "first_at": _iso(first),
                    "last_at": _iso(final),
                    "span_ms": None if first is None or final is None else _ms(final - first),
                    "runs": len(self.rows.runs),
                    **steps.json(),
                    **self.call_sums.json(),
                    "files_named": self.file_refs,
                },
                "by_kind": by_kind,
                "by_event": dict(sorted(by_name.items())),
                "by_stage": by_stage,
                "by_step": self.by_step(),
            },
            "requests": requests,
            "problems": problems,
            "gaps": gaps,
            "not_checked": list(NOT_CHECKED),
            "known_limits": list(KNOWN_LIMITS),
            "matching": MATCHING_RULE,
            "clock": CLOCK_NOTE,
            "payloads": dict(self.payloads),
            "pictures": {
                **self.picture_sums,
                "by_source": dict(sorted(self.picture_sums["by_source"].items())),
            },
        }


def verdict_summary(open_gaps: int, open_problems: int) -> str:
    complete = (
        "COMPLETE: no open gap"
        if not open_gaps
        else f"NOT COMPLETE: {open_gaps} open gap{'s' if open_gaps != 1 else ''}"
    )
    healthy = (
        "HEALTHY: no open problem"
        if not open_problems
        else f"NOT HEALTHY: {open_problems} open problem{'s' if open_problems != 1 else ''}"
    )
    return f"{complete}. {healthy}."


#: A call row's status as an entry's (``cancelled``: EVAL_REPORT 168).
CALL_STATUS: Final = {"ok": STATUS_OK, "error": STATUS_ERROR, "cancelled": STATUS_CANCELLED}


def call_facts(call: LlmCall) -> dict[str, Any]:
    """A paid call's own facts, under the ``llm_calls`` column names (as ``GET .../calls``
    names them; docs/api/STUDY_TRACE.md section 8 maps them to ``gen_ai.*``)."""
    return {
        "kind": call.kind,
        "provider": call.provider,
        "endpoint": call.endpoint,
        "requested_model": call.requested_model,
        "model": call.model,
        "response_id": call.response_id,
        "provider_request_id": call.request_id,
        "finish_reason": call.finish_reason,
        "error": call.error,
        "component": call.component,
        "prompt_name": call.prompt_name,
        "prompt_version": call.prompt_version,
        "prompt_sha256": call.prompt_sha256,
        "reasoning_effort": call.reasoning_effort,
        "max_output_tokens": call.max_output_tokens,
        "temperature": call.temperature,
        "response_format": call.response_format,
        "image_count": call.image_count,
        "image_bytes": call.image_bytes,
        "input_tokens": call.input_tokens,
        "output_tokens": call.output_tokens,
        "cache_read_input_tokens": call.cache_read_input_tokens,
        "cache_creation_input_tokens": call.cache_creation_input_tokens,
        "reasoning_output_tokens": call.reasoning_output_tokens,
        "quantity": _str(call.quantity),
        "unit": call.unit,
        "unit_price_usd": _str(call.unit_price_usd),
        "cost_usd": _money(call.cost_usd),
        "price_row": call.price_row,
        "pricing_version": call.pricing_version,
        "latency_ms": call.latency_ms,
        "elapsed_ms": call.elapsed_ms,
        "build_sha": call.build_sha,
        "request_uri": call.request_uri,
        "request_sha256": call.request_sha256,
        "response_uri": call.response_uri,
        "response_sha256": call.response_sha256,
        # The attempt (EVAL_REPORT 168): null on a row recorded as the whole call.
        "logical_call_id": _str(call.logical_call_id),
        "call_attempt": call.call_attempt,
        "followed_by": call.followed_by,
        "error_kind": call.error_kind,
        "http_status": call.http_status,
        "developer_only": bool(call.developer_only),
        # Whether the cost stands on usage the provider reported; a failed attempt with none
        # is priced at 0, which is what is known, not a proof that nothing was billed.
        "usage_reported": not call.developer_only,
    }


def build_trace(
    rows: TraceRows,
    *,
    files: Mapping[str, FileRead] | None = None,
    payload_ids: Iterable[str] | None = None,
    max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
    max_total_payload_bytes: int = DEFAULT_MAX_TOTAL_PAYLOAD_BYTES,
    quiet_ms: int = DEFAULT_QUIET_MS,
) -> dict[str, Any]:
    """The study's trace as one JSON-ready document (module doc).

    ``files``: what opening the stored files found, by URI
    (:func:`basis.audit.trace_files.read_files`); None when they were not opened, which the
    document says and counts as an open gap. ``payload_ids``: the ``llm_calls`` ids whose
    stored request and response are inlined from ``files`` (None: none). Pure: no I/O, no
    clock (an open step's age is measured to ``rows.read_at``).
    """
    wanted = None if payload_ids is None else frozenset(payload_ids)
    document = _Builder(rows, files, wanted, max_payload_bytes, quiet_ms).build()
    document["payloads"]["max_bytes_total"] = max_total_payload_bytes
    return document


def page(document: dict[str, Any], *, after: int | None, limit: int) -> dict[str, Any]:
    """The document with the ``limit`` entries after entry ``after`` (None: from the first)
    and ``next_cursor`` (the last entry's ``seq``, None on the last page)."""
    entries = document["entries"]
    start = 0 if after is None else after
    chosen = entries[start : start + limit]
    more = start + limit < len(entries)
    return {**document, "entries": chosen, "next_cursor": chosen[-1]["seq"] if more else None}


def main(argv: list[str] | None = None) -> int:
    """``python -m basis.audit.study_trace``: the command (:mod:`basis.audit.trace_console`)."""
    from basis.audit.trace_console import main as console_main

    return console_main(argv)


__all__ = [
    "CLOCK_NOTE",
    "DEFAULT_QUIET_MS",
    "ENVELOPE",
    "GAPS",
    "KINDS",
    "KNOWN_LIMITS",
    "MATCHING_RULE",
    "MAX_ITEMS_PER_CODE",
    "NOT_CHECKED",
    "PROBLEMS",
    "SCHEMA_VERSION",
    "STATUSES",
    "build_trace",
    "call_facts",
    "event_kind",
    "event_status",
    "page",
    "verdict_summary",
]


if __name__ == "__main__":
    import sys

    sys.exit(main())
