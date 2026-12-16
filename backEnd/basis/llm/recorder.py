"""Writes one ``llm_calls`` row per paid call, in its own short transaction: the ledger.

Since EVAL_REPORT 168 a model call is one row an attempt (``LLM_LEDGER_ATTEMPTS``, on by
default; :mod:`basis.llm.attempts`): an attempt the provider retried or the pool sent to the
other host, a failure with no usage reported and a call cancelled in flight are rows too,
linked by ``logical_call_id`` and numbered by ``call_attempt``. A failed attempt with no usage
reported is ``developer_only``: priced at 0 (:func:`price_entry`, never a guess; the database
refuses any other cost) and left out of every firm-facing read.

The row is written right after the call returns (or fails after reaching the model),
independently of the activity's work transaction: the tokens were spent even if the
activity later rolls back or is retried, and the study budget is a SUM over these rows
(BUILD_PLAN section 3), so a rolled-back record would let a retried activity overspend.

What a row holds (EVAL_REPORT section 40; the columns of :class:`basis.db.models.LlmCall`,
named after the OpenTelemetry GenAI semantic conventions where one exists): which component
called (stage, activity and attempt, Python module and function, prompt name, version and
sha256, worker build), which model it asked for and which the provider says answered (with
the response id and the endpoint), the request parameters as sent, what the call was about
(``entity_type``/``entity_id``), the tokens of every kind as reported, the cost with the
price row and table version it came from, the latency, the finish reason, and references to
the stored request and response. Rows of ``kind`` other than ``chat`` are the non-token
paid steps (an Azure Document Intelligence analysis per page, a SAM 3 prediction per
second): :meth:`Recorder.record_step`.

Payloads: the request (system prompt, messages as sent with every image replaced by its ref,
media type, byte size and sha256, the tool definitions, the response schema) and the raw
response go to ``studies/<study id>/llm/<call id>.request.json`` / ``.response.json`` through
the storage abstraction; the row keeps each object's URI and sha256. Anything shaped like an
API key is redacted before writing (:func:`basis.llm.errors.redact_api_keys`); credentials
never reach the payload builder in the first place (headers are not recorded). A storage
failure is logged and the row is still written, without references: the spend must be
counted even when the archive is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.db.repositories.llm_call import LlmCallRepository
from basis.db.repositories.study_event import context_user_id
from basis.db.repositories.study_event import request_id as context_request_id
from basis.db.session import session_scope
from basis.llm.cost import COST_QUANTUM, PRICING_VERSION, cost_decimal, priced_as
from basis.llm.errors import redact_api_keys
from basis.llm.provider import Usage
from basis.storage.base import SCHEME, Storage, StorageError

logger = logging.getLogger("basis.llm.recorder")

KIND_CHAT = "chat"
KIND_DOCUMENT_ANALYSIS = "document_analysis"
KIND_LOCALIZATION = "localization"
KIND_SEGMENTATION = "segmentation"
KINDS = (KIND_CHAT, KIND_DOCUMENT_ANALYSIS, KIND_LOCALIZATION, KIND_SEGMENTATION)
STATUS_OK = "ok"
STATUS_ERROR = "error"
# An attempt the caller cancelled (a deadline, an activity cancellation): not an error, as
# OpenTelemetry treats a cancellation the caller asked for (EVAL_REPORT 168).
STATUS_CANCELLED = "cancelled"
STATUSES = (STATUS_OK, STATUS_ERROR, STATUS_CANCELLED)
CONTENT_TYPE = "application/json"
MAX_ERROR = 1000
NO_USAGE = Usage(input_tokens=0, output_tokens=0)


@dataclass(frozen=True, slots=True)
class AttemptMark:
    """Which attempt of which logical call a row is (EVAL_REPORT 168, :mod:`basis.llm.attempts`):
    the call's id, the attempt's number from 1, and what followed it (``retry``,
    ``fallback``; ``None`` on the attempt whose outcome the caller got)."""

    logical_call_id: uuid.UUID
    call_attempt: int
    followed_by: str | None = None


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """Everything a paid call is recorded with, before the recorder prices and stores it.

    Build one with :func:`basis.llm.call.chat_entry` for a model call; the activities build
    the non-token kinds directly. ``request_payload``/``response_payload`` are the documents
    to archive (``None``: nothing to store).
    """

    study_id: uuid.UUID
    run_id: uuid.UUID | None
    activity: str | None
    provider: str
    model: str
    usage: Usage = NO_USAGE
    latency_ms: int | None = None
    prompt_version: str | None = None
    kind: str = KIND_CHAT
    status: str = STATUS_OK
    error: str | None = None
    stage: str | None = None
    revision: int | None = None
    activity_attempt: int | None = None
    component: str | None = None
    prompt_name: str | None = None
    prompt_sha256: str | None = None
    entity_type: str | None = None
    entity_id: uuid.UUID | None = None
    requested_model: str | None = None
    endpoint: str | None = None
    response_id: str | None = None
    request_id: str | None = None
    finish_reason: str | None = None
    request_params: dict[str, Any] = field(default_factory=dict)
    # Non-token kinds: what was bought and at what unit price; ``cost_usd`` is what the
    # provider charged (or what the budget was charged), stored as given.
    quantity: Decimal | None = None
    unit: str | None = None
    unit_price_usd: Decimal | None = None
    cost_usd: Decimal | None = None
    elapsed_ms: int | None = None
    request_payload: dict[str, Any] | None = None
    response_payload: dict[str, Any] | None = None
    # What caused the call (EVAL_REPORT 166): the API request and its user in the log context
    # where the entry is built (the API's request, or in the worker the request the activity's
    # origin names); None outside one.
    api_request_id: str | None = field(default_factory=context_request_id)
    user_id: uuid.UUID | None = field(default_factory=context_user_id)
    # The attempt (EVAL_REPORT 168): which attempt of which logical call (None: a row written
    # with LLM_LEDGER_ATTEMPTS off, or a non-token step), how a failed one failed
    # (:data:`basis.llm.attempts.ERROR_KINDS`) and its HTTP status where one came back.
    # ``developer_only``: a failed attempt the provider reported no usage for, which the
    # ledger did not record before 168; it costs 0 (the database refuses anything else) and
    # no firm-facing read shows it.
    attempt: AttemptMark | None = None
    error_kind: str | None = None
    http_status: int | None = None
    developer_only: bool = False


@dataclass(frozen=True, slots=True)
class CallRecord:
    """What was recorded: the entry, priced, with its id and payload references."""

    id: uuid.UUID
    entry: LedgerEntry
    cost_usd: Decimal
    price_row: str | None
    pricing_version: str | None
    request_uri: str | None = None
    request_sha256: str | None = None
    response_uri: str | None = None
    response_sha256: str | None = None

    # The fields tests and callers read most, as attributes of the record itself.
    @property
    def study_id(self) -> uuid.UUID:
        return self.entry.study_id

    @property
    def run_id(self) -> uuid.UUID | None:
        return self.entry.run_id

    @property
    def activity(self) -> str | None:
        return self.entry.activity

    @property
    def prompt_version(self) -> str | None:
        return self.entry.prompt_version

    @property
    def provider(self) -> str:
        return self.entry.provider

    @property
    def model(self) -> str:
        return self.entry.model

    @property
    def usage(self) -> Usage:
        return self.entry.usage

    @property
    def latency_ms(self) -> int | None:
        return self.entry.latency_ms

    @property
    def kind(self) -> str:
        return self.entry.kind

    @property
    def status(self) -> str:
        return self.entry.status

    @property
    def component(self) -> str | None:
        return self.entry.component

    @property
    def entity_type(self) -> str | None:
        return self.entry.entity_type

    @property
    def entity_id(self) -> uuid.UUID | None:
        return self.entry.entity_id

    @property
    def request_params(self) -> dict[str, Any]:
        return self.entry.request_params


class Recorder(Protocol):
    async def record(self, entry: LedgerEntry) -> CallRecord:
        """Persist the call, priced, and return what was recorded."""
        ...


# --------------------------------------------------------------------------- columns


def prompt_name_of(prompt_version: str | None) -> str | None:
    """The ``<name>`` of a ``<name>/<version>`` id, for an entry built without one."""
    return prompt_version.partition("/")[0] if prompt_version else None


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _int(value: object) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _float(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def ledger_columns(record: CallRecord, *, build_sha: str | None = None) -> dict[str, Any]:
    """Every ``llm_calls`` column of a priced record except ``created_at`` and ``org_id`` (the
    database fills both: ``org_id`` is the study's firm, migration 0044), keyed by column
    name: what :meth:`LlmCallRepository.add_record` writes and what the evaluation ledger
    (:mod:`evals.record`) writes as one JSONL line, so the two are the same record by
    construction (``tests/unit/llm/test_ledger_columns.py`` holds the key set equal to the
    table's columns but those two)."""
    e = record.entry
    return {
        "id": record.id,
        "study_id": e.study_id,
        "run_id": e.run_id,
        "activity": e.activity,
        "provider": e.provider,
        "model": e.model,
        "prompt_version": e.prompt_version,
        "input_tokens": e.usage.input_tokens,
        "output_tokens": e.usage.output_tokens,
        "cost_usd": record.cost_usd,
        "latency_ms": e.latency_ms,
        "kind": e.kind,
        "status": e.status,
        "error": e.error,
        "stage": e.stage,
        "revision": e.revision,
        "activity_attempt": e.activity_attempt,
        "component": e.component,
        "prompt_name": e.prompt_name or prompt_name_of(e.prompt_version),
        "prompt_sha256": e.prompt_sha256,
        "build_sha": build_sha,
        "entity_type": e.entity_type,
        "entity_id": e.entity_id,
        "requested_model": e.requested_model,
        "endpoint": e.endpoint,
        "response_id": e.response_id,
        "request_id": e.request_id,
        "finish_reason": e.finish_reason,
        "reasoning_effort": _text(e.request_params.get("reasoning_effort")),
        "max_output_tokens": _int(e.request_params.get("max_output_tokens")),
        "temperature": _float(e.request_params.get("temperature")),
        "response_format": _text(e.request_params.get("response_format")),
        "image_count": _int(e.request_params.get("image_count")),
        "image_bytes": _int(e.request_params.get("image_bytes")),
        "request_params": e.request_params or None,
        "cache_read_input_tokens": e.usage.cache_read_input_tokens,
        "cache_creation_input_tokens": e.usage.cache_creation_input_tokens,
        "reasoning_output_tokens": e.usage.reasoning_output_tokens,
        "quantity": e.quantity,
        "unit": e.unit,
        "unit_price_usd": e.unit_price_usd,
        "price_row": record.price_row,
        "pricing_version": record.pricing_version,
        "elapsed_ms": e.elapsed_ms,
        "request_uri": record.request_uri,
        "request_sha256": record.request_sha256,
        "response_uri": record.response_uri,
        "response_sha256": record.response_sha256,
        "api_request_id": e.api_request_id,
        "user_id": e.user_id,
        "logical_call_id": None if e.attempt is None else e.attempt.logical_call_id,
        "call_attempt": None if e.attempt is None else e.attempt.call_attempt,
        "followed_by": None if e.attempt is None else e.attempt.followed_by,
        "error_kind": e.error_kind,
        "http_status": e.http_status,
        "developer_only": e.developer_only,
    }


# --------------------------------------------------------------------------- pricing


def price_entry(entry: LedgerEntry) -> tuple[Decimal, str | None, str | None]:
    """``(cost, price_row, pricing_version)`` of an entry: a model call is priced from its
    usage by the table (:func:`basis.llm.cost.cost_decimal`); a non-token kind keeps the
    cost it was given (what the provider metered), or ``quantity x unit_price`` when the
    caller gave none, and names no price row."""
    if entry.developer_only:
        # A failed attempt with no usage reported: nothing to price, never a guess.
        return Decimal(0).quantize(COST_QUANTUM), None, PRICING_VERSION
    if entry.kind == KIND_CHAT:
        return cost_decimal(entry.model, entry.usage), priced_as(entry.model), PRICING_VERSION
    if entry.cost_usd is not None:
        cost = Decimal(entry.cost_usd)
    elif entry.quantity is not None and entry.unit_price_usd is not None:
        cost = Decimal(entry.quantity) * Decimal(entry.unit_price_usd)
    else:
        cost = Decimal(0)
    return cost.quantize(COST_QUANTUM, rounding=ROUND_HALF_UP), None, PRICING_VERSION


# --------------------------------------------------------------------------- payloads


def payload_bytes(payload: dict[str, Any]) -> bytes:
    """Canonical JSON of a payload with API-key-shaped strings redacted."""
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return redact_api_keys(text).encode("utf-8")


def payload_uri(bucket: str, study_id: uuid.UUID, call_id: uuid.UUID, part: str) -> str:
    return f"{SCHEME}{bucket}/studies/{study_id}/llm/{call_id}.{part}.json"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


Put = Callable[[str, bytes, str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class PayloadRefs:
    request_uri: str | None = None
    request_sha256: str | None = None
    response_uri: str | None = None
    response_sha256: str | None = None


def priced_payload(record: CallRecord, part: str, payload: dict[str, Any]) -> dict[str, Any]:
    """The stored document: the payload under the call id, with the ledger's pricing on
    the response part (cost, price row, pricing version), so each file lists its model,
    parameters, tokens and cost on its own."""
    document: dict[str, Any] = {"call_id": str(record.id), **payload}
    if part == "response":
        document["cost_usd"] = str(record.cost_usd)
        document["price_row"] = record.price_row
        document["pricing_version"] = record.pricing_version
    return document


async def archive_payloads(record: CallRecord, bucket: str, put: Put) -> PayloadRefs:
    """Write the entry's request and response payloads through ``put`` and return their
    references; a payload whose write fails is logged and left unreferenced."""
    entry = record.entry
    refs: dict[str, str] = {}
    parts = (("request", entry.request_payload), ("response", entry.response_payload))
    for part, payload in parts:
        if payload is None:
            continue
        data = payload_bytes(priced_payload(record, part, payload))
        uri = payload_uri(bucket, entry.study_id, record.id, part)
        try:
            await put(uri, data, CONTENT_TYPE)
        except StorageError:
            logger.error("ledger payload %s not stored; the row is written without it", uri)
            continue
        refs[f"{part}_uri"] = uri
        refs[f"{part}_sha256"] = sha256_hex(data)
    return PayloadRefs(**refs)


def with_refs(record: CallRecord, refs: PayloadRefs) -> CallRecord:
    return replace(
        record,
        request_uri=refs.request_uri,
        request_sha256=refs.request_sha256,
        response_uri=refs.response_uri,
        response_sha256=refs.response_sha256,
    )


# --------------------------------------------------------------------------- recorders


def records_attempts(recorder: object) -> bool:
    """Whether calls recorded by ``recorder`` write one row per attempt (EVAL_REPORT 168;
    ``LLM_LEDGER_ATTEMPTS``). A recorder that does not say does (the evaluation ledgers)."""
    return bool(getattr(recorder, "records_attempts", True))


class LlmCallRecorder:
    """The production recorder: an ``llm_calls`` row through :class:`LlmCallRepository`,
    the payloads through ``storage`` (none archived when no storage is given).
    ``attempts``: one row per attempt of a model call (``LLM_LEDGER_ATTEMPTS``,
    :mod:`basis.llm.attempts`)."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        storage: Storage | None = None,
        bucket: str | None = None,
        build_sha: str | None = None,
        attempts: bool = True,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._storage = storage if bucket else None
        self._bucket = bucket
        self._build_sha = build_sha
        self.records_attempts = attempts

    async def record(self, entry: LedgerEntry) -> CallRecord:
        cost, price_row, pricing_version = price_entry(entry)
        record = CallRecord(
            id=uuid.uuid4(),
            entry=entry,
            cost_usd=cost,
            price_row=price_row,
            pricing_version=pricing_version,
        )
        if self._storage is not None and self._bucket is not None:
            refs = await archive_payloads(record, self._bucket, self._storage.put)
            record = with_refs(record, refs)
        async with session_scope(self._sessionmaker) as session:
            await LlmCallRepository(session).add_record(record, build_sha=self._build_sha)
        return record

    async def spent_usd(self, study_id: uuid.UUID) -> Decimal:
        async with session_scope(self._sessionmaker) as session:
            return await LlmCallRepository(session).spent_usd(study_id)


@dataclass
class MemoryRecorder:
    """Keeps records in a list and payloads in a dict (unit tests that need no database)."""

    records: list[CallRecord] = field(default_factory=list)
    payloads: dict[str, bytes] = field(default_factory=dict)
    bucket: str = "memory"
    records_attempts: bool = True

    async def record(self, entry: LedgerEntry) -> CallRecord:
        cost, price_row, pricing_version = price_entry(entry)
        record = CallRecord(
            id=uuid.uuid4(),
            entry=entry,
            cost_usd=cost,
            price_row=price_row,
            pricing_version=pricing_version,
        )

        async def keep(uri: str, data: bytes, content_type: str) -> None:
            self.payloads[uri] = data

        record = with_refs(record, await archive_payloads(record, self.bucket, keep))
        self.records.append(record)
        return record

    def spent(self) -> Decimal:
        return sum((r.cost_usd for r in self.records), Decimal(0))
