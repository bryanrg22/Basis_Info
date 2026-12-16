"""One budgeted, recorded model call: reserve -> call -> record -> charge.

Every LLM call in ``basis`` goes through :func:`call_model` (S3_SPEC section 0):

1. ``budget.reserve(estimate)`` before calling, with :func:`basis.llm.cost.estimate_usd`
   (prompt length, images, and the full ``max_tokens`` of output). Not enough budget
   raises :class:`BudgetExceededError` and nothing is sent.
2. The provider call.
3. The record (``llm_calls`` row, :mod:`basis.llm.recorder`) as soon as the call has reached
   the model, including when the answer was unusable (:class:`ProviderBadResponse` carries
   the usage; the row is ``status = error`` with the reason).
4. ``budget.charge(actual)``; if the real cost pushed the study over its budget this
   raises :class:`BudgetExceededError` after the fact. The caller discards that result:
   the hard cap holds and the overspend is bounded by one call.

Every attempt (EVAL_REPORT 168): with ``LLM_LEDGER_ATTEMPTS`` on (the default) the call is
one logical call of one or more attempts (:class:`CallAttempts`, :mod:`basis.llm.attempts`).
An attempt the provider retried or the pool moved to the other host writes its row when it
fails; the outcome the caller gets writes the last one, including a failure that reported no
usage (a 429, a 5xx, a timeout, a refused request: ``developer_only``, cost 0, which the
ledger dropped before) and a call cancelled or broken by our own code in flight (status
``cancelled`` or ``error``). Only a row that carries reported usage charges the budget, as
before.

What the record knows about the call comes from three places: the :class:`CallContext`
(who pays, and the calling component: stage, activity and attempt, revision, the entity the
call is about), the request (the prompt and its parameters) and the response or error (the
model that answered, the usage, the identifiers, the finish reason). The Python module and
function that called :func:`call_model` are read from the stack (:func:`caller_component`),
like OpenTelemetry's ``code.function.name``, so no caller has to name itself.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import sys
import time
import uuid
from dataclasses import dataclass, field, replace
from decimal import Decimal
from types import FrameType
from typing import Any

from basis.llm import attempts as attempt_log
from basis.llm import prompts
from basis.llm.cost import estimate_usd
from basis.llm.errors import ProviderError
from basis.llm.provider import (
    Budget,
    BudgetExceededError,
    ChatProvider,
    ChatRequest,
    ChatResponse,
    ImagePart,
    Message,
    Usage,
    request_params,
)
from basis.llm.recorder import (
    NO_USAGE,
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_OK,
    AttemptMark,
    CallRecord,
    LedgerEntry,
    Recorder,
    records_attempts,
    sha256_hex,
)

logger = logging.getLogger("basis.llm.call")

LLM_PACKAGE = "basis.llm"
MAX_ERROR = 1000


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who is paying for a call, where it is recorded, and which component is calling.

    ``stage``, ``revision`` and ``activity_attempt`` describe the activity execution;
    ``entity_type``/``entity_id`` the thing the call is about (``photo`` with the document
    id, ``room``, ``component``, ``appraisal``): :meth:`about` derives a context for one
    entity from the activity's.
    """

    study_id: uuid.UUID
    run_id: uuid.UUID | None
    activity: str
    budget: Budget
    recorder: Recorder
    stage: str | None = None
    revision: int | None = None
    activity_attempt: int | None = None
    entity_type: str | None = None
    entity_id: uuid.UUID | None = None

    def about(self, entity_type: str, entity_id: uuid.UUID | str | None) -> CallContext:
        """This context for calls about one entity."""
        parsed = entity_id if isinstance(entity_id, uuid.UUID | type(None)) else _uuid(entity_id)
        return replace(self, entity_type=entity_type, entity_id=parsed)


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def estimate_request_usd(request: ChatRequest) -> float:
    chars = len(request.system) + sum(len(m.content) for m in request.messages)
    images = sum(len(m.images) for m in request.messages)
    return estimate_usd(request.model, request.max_tokens, chars, images)


def caller_component(skip_frames: int = 1) -> str | None:
    """``module.qualname`` of the nearest caller outside :mod:`basis.llm` (the component
    that made the call, as the ledger records it); ``None`` when there is none."""
    frame: FrameType | None = sys._getframe(skip_frames)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if module != LLM_PACKAGE and not module.startswith(LLM_PACKAGE + "."):
            return f"{module}.{frame.f_code.co_qualname}"
        frame = frame.f_back
    return None


# --------------------------------------------------------------------------- payloads


def _image_record(image: ImagePart) -> dict[str, Any]:
    """An image as the stored request keeps it: never the bytes."""
    data = image.data_base64.encode("ascii")
    try:
        raw = base64.b64decode(data, validate=False)
    except ValueError:
        raw = b""
    return {
        "ref": image.ref,
        "media_type": image.media_type,
        "detail": image.detail,
        "bytes": len(raw),
        "sha256": sha256_hex(raw),
    }


def _message_record(message: Message) -> dict[str, Any]:
    record: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.name is not None:
        record["name"] = message.name
    if message.tool_call_id is not None:
        record["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        record["tool_calls"] = [c.model_dump(mode="json") for c in message.tool_calls]
    if message.images:
        record["images"] = [_image_record(i) for i in message.images]
    return record


def request_payload(
    request: ChatRequest, ctx: CallContext, params: dict[str, Any]
) -> dict[str, Any]:
    """The request as sent, for the archive (module doc): images replaced by their record."""
    prompt = _prompt_identity(request.prompt_version)
    return {
        "study_id": str(ctx.study_id),
        "activity": ctx.activity,
        "entity": {"type": ctx.entity_type, "id": _str(ctx.entity_id)},
        "requested_model": request.model,
        "prompt": prompt,
        "params": params,
        "system": request.system,
        "messages": [_message_record(m) for m in request.messages],
        "tools": [t.model_dump(mode="json") for t in request.tools],
        "response_schema": (
            None if request.response_model is None else request.response_model.model_json_schema()
        ),
    }


def _str(value: object) -> str | None:
    return None if value is None else str(value)


def _prompt_identity(prompt_version: str | None) -> dict[str, str | None]:
    """``{name, version, sha256}`` of ``"<name>/<version>"``; the sha256 only for a released
    prompt (``basis.llm.prompts``), ``None`` for an ad-hoc version id."""
    if not prompt_version:
        return {"name": None, "version": None, "sha256": None}
    name, sep, version = prompt_version.partition("/")
    if not sep:
        return {"name": prompt_version, "version": None, "sha256": None}
    try:
        sha = prompts.load(name, version).sha256
    except prompts.PromptError:
        sha = None
    return {"name": name, "version": version, "sha256": sha}


# --------------------------------------------------------------------------- entries


def chat_entry(
    ctx: CallContext,
    request: ChatRequest,
    *,
    provider: str,
    model: str,
    usage: Usage,
    status: str = STATUS_OK,
    error: str | None = None,
    latency_ms: int | None = None,
    elapsed_ms: int | None = None,
    response_id: str | None = None,
    request_id: str | None = None,
    finish_reason: str | None = None,
    endpoint: str | None = None,
    params: dict[str, Any] | None = None,
    raw: dict[str, Any] | None = None,
    text: str = "",
    component: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    attempt: AttemptMark | None = None,
    error_kind: str | None = None,
    http_status: int | None = None,
    developer_only: bool = False,
) -> LedgerEntry:
    """The ledger entry of one model call attempt (answered, or failed).
    ``tools`` are the tool calls this answer asked for, as the caller executed them (name,
    arguments, outcome, duration), stored in the response payload. ``attempt`` and the three
    after it: which attempt of which logical call, and how a failed one failed
    (EVAL_REPORT 168)."""
    sent = params if params else request_params(request)
    prompt = _prompt_identity(request.prompt_version)
    response: dict[str, Any] = {
        "status": status,
        "error": error,
        "provider": provider,
        "model": model,
        "response_id": response_id,
        "request_id": request_id,
        "finish_reason": finish_reason,
        "latency_ms": latency_ms,
        "elapsed_ms": elapsed_ms,
        "usage": usage.model_dump(mode="json"),
        "usage_raw": (raw or {}).get("usage"),
        "text": text,
        "tool_calls": tools or [],
        "raw": raw,
    }
    if attempt is not None:
        response["attempt"] = {
            "logical_call_id": str(attempt.logical_call_id),
            "call_attempt": attempt.call_attempt,
            "followed_by": attempt.followed_by,
            "error_kind": error_kind,
            "http_status": http_status,
            "usage_reported": not developer_only,
        }
    return LedgerEntry(
        study_id=ctx.study_id,
        run_id=ctx.run_id,
        activity=ctx.activity,
        provider=provider,
        model=model,
        usage=usage,
        latency_ms=latency_ms,
        prompt_version=request.prompt_version,
        status=status,
        error=None if error is None else error[:MAX_ERROR],
        stage=ctx.stage,
        revision=ctx.revision,
        activity_attempt=ctx.activity_attempt,
        component=component,
        prompt_name=prompt["name"],
        prompt_sha256=prompt["sha256"],
        entity_type=ctx.entity_type,
        entity_id=ctx.entity_id,
        requested_model=request.model,
        endpoint=endpoint,
        response_id=response_id,
        request_id=request_id,
        finish_reason=finish_reason,
        request_params=sent,
        elapsed_ms=elapsed_ms,
        request_payload=request_payload(request, ctx, sent),
        response_payload=response,
        attempt=attempt,
        error_kind=error_kind,
        http_status=http_status,
        developer_only=developer_only,
    )


def failed_entry(
    ctx: CallContext,
    request: ChatRequest,
    error: ProviderError,
    *,
    provider: str,
    elapsed_ms: int | None,
    component: str | None,
    attempt: AttemptMark | None,
) -> LedgerEntry:
    """The entry of an attempt that failed with a provider error: priced from the usage the
    error carries (an answer that could not be used), else ``developer_only`` at cost 0."""
    return chat_entry(
        ctx,
        request,
        provider=error.provider or provider,
        model=error.model or request.model,
        usage=error.usage if error.usage is not None else NO_USAGE,
        status=STATUS_ERROR,
        error=f"{type(error).__name__}: {error}",
        latency_ms=error.latency_ms,
        elapsed_ms=elapsed_ms,
        response_id=error.response_id,
        request_id=error.request_id,
        finish_reason=error.finish_reason,
        endpoint=error.endpoint,
        params=error.request_params,
        raw=error.raw,
        component=component,
        attempt=attempt,
        error_kind=attempt_log.error_kind(error),
        http_status=error.status,
        developer_only=error.usage is None,
    )


@dataclass
class CallAttempts:
    """The attempts of one logical call (EVAL_REPORT 168): the :class:`AttemptSink` the
    providers and the pool report a swallowed failure to, and the numbering of the rows.

    Rows that carry money are written as the ledger always wrote them: a failure there fails
    the call (the spend must be counted). A ``developer_only`` row (cost 0) is written
    best-effort: a write that fails is logged and skipped, which the study trace then reports
    as a missing attempt (``call_attempt_missing``, ``call_final_missing``), never as a
    complete call.
    """

    ctx: CallContext
    request: ChatRequest
    component: str | None
    logical_call_id: uuid.UUID = field(default_factory=uuid.uuid4)
    numbered: int = 0
    host: str | None = None
    lost: int = 0

    @classmethod
    def open(
        cls, ctx: CallContext, request: ChatRequest, component: str | None
    ) -> CallAttempts | None:
        """The attempts of a new call, or ``None`` when the recorder records one row per
        call only (``LLM_LEDGER_ATTEMPTS=off``: the ledger as before section 168)."""
        if not records_attempts(ctx.recorder):
            return None
        return cls(ctx=ctx, request=request, component=component)

    def mark(self, followed_by: str | None = None) -> AttemptMark:
        """The next attempt's mark (each number is handed out once)."""
        self.numbered += 1
        return AttemptMark(self.logical_call_id, self.numbered, followed_by)

    def sending(self, provider: str) -> None:
        self.host = provider

    async def superseded(self, error: ProviderError, *, then: str, provider: str) -> None:
        if then not in attempt_log.FOLLOWED_BY:
            raise ValueError(f"followed_by must be one of {attempt_log.FOLLOWED_BY}")
        entry = failed_entry(
            self.ctx,
            self.request,
            error,
            provider=provider,
            elapsed_ms=error.latency_ms,
            component=self.component,
            attempt=self.mark(then),
        )
        recorded = await self.write(entry)
        if recorded is not None and error.usage is not None:
            # Spent on an attempt that did not end the call (never today: only a 429 or a
            # 5xx is retried); charged, and the cap is checked on the next reservation.
            with contextlib.suppress(BudgetExceededError):
                self.ctx.budget.charge(float(recorded.cost_usd))

    async def write(self, entry: LedgerEntry) -> CallRecord | None:
        if not entry.developer_only:
            return await self.ctx.recorder.record(entry)
        try:
            # Awaited directly, not shielded: a shield is a task of its own, which would make
            # every failed call yield to the event loop where it did not before and reorder
            # the callers' tasks. A cancellation that lands inside this write can lose the
            # row; the numbering makes that a visible hole on the trace.
            return await self.ctx.recorder.record(entry)
        except asyncio.CancelledError:
            raise
        except Exception:
            self.lost += 1
            logger.exception(
                "attempt %s of call %s not recorded", entry.attempt, self.logical_call_id
            )
            return None

    async def interrupted(
        self, exc: BaseException, *, provider: str, elapsed_ms: int | None
    ) -> None:
        """The last row of a call that ended in something other than an answer or a provider
        error: cancelled in flight (``cancelled``) or broken by our own code (``internal``).
        Never raises: the caller re-raises ``exc``."""
        cancelled = isinstance(exc, asyncio.CancelledError)
        entry = chat_entry(
            self.ctx,
            self.request,
            provider=self.host or provider,
            model=self.request.model,
            usage=NO_USAGE,
            status=STATUS_CANCELLED if cancelled else STATUS_ERROR,
            error=f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__,
            elapsed_ms=elapsed_ms,
            component=self.component,
            attempt=self.mark(),
            error_kind=attempt_log.error_kind(exc),
            developer_only=True,
        )
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await self.write(entry)


async def record_response(
    ctx: CallContext,
    request: ChatRequest,
    response: ChatResponse,
    *,
    elapsed_ms: int | None = None,
    component: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    attempts: CallAttempts | None = None,
) -> CallRecord:
    """Record an answered call (for the loops that call the provider themselves, such as
    the classifier's, which also passes the tool calls it executed for this answer);
    :func:`call_model` does this for everything else. ``attempts``: the call's attempts, so
    the answer is numbered after the ones that failed (EVAL_REPORT 168)."""
    entry = chat_entry(
        ctx,
        request,
        provider=response.provider,
        model=response.model,
        usage=response.usage,
        latency_ms=response.latency_ms,
        elapsed_ms=elapsed_ms,
        response_id=response.response_id,
        request_id=response.request_id,
        finish_reason=response.finish_reason,
        endpoint=response.endpoint,
        params=response.request_params,
        raw=response.raw,
        text=response.text,
        component=component or caller_component(2),
        tools=tools,
        attempt=None if attempts is None else attempts.mark(),
    )
    return await ctx.recorder.record(entry)


async def record_error(
    ctx: CallContext,
    request: ChatRequest,
    error: ProviderError,
    *,
    provider: str,
    elapsed_ms: int | None = None,
    component: str | None = None,
    attempts: CallAttempts | None = None,
) -> CallRecord | None:
    """Record a call that failed. With ``attempts`` (EVAL_REPORT 168) every failure is the
    call's last row: one that reported no usage is ``developer_only`` at cost 0 (``None``
    when that best-effort write failed). Without, as before 168: only a failure that
    reached the model (the error carries usage) is recorded, ``None`` otherwise."""
    if error.usage is None and attempts is None:
        return None
    entry = failed_entry(
        ctx,
        request,
        error,
        provider=provider,
        elapsed_ms=elapsed_ms,
        component=component or caller_component(2),
        attempt=None if attempts is None else attempts.mark(),
    )
    if attempts is not None:
        return await attempts.write(entry)
    return await ctx.recorder.record(entry)


async def call_model(
    provider: ChatProvider, request: ChatRequest, ctx: CallContext
) -> ChatResponse:
    component = caller_component(2)
    ctx.budget.reserve(estimate_request_usd(request))
    attempts = CallAttempts.open(ctx, request, component)
    started = time.perf_counter()
    token = attempt_log.activate(attempts)
    try:
        response = await provider.complete(request)
    except ProviderError as error:
        attempt_log.deactivate(token)
        recorded = await record_error(
            ctx,
            request,
            error,
            provider=getattr(provider, "name", "unknown"),
            elapsed_ms=_elapsed_ms(started),
            component=component,
            attempts=attempts,
        )
        if recorded is not None and error.usage is not None:
            ctx.budget.charge(float(recorded.cost_usd))
        raise
    except BaseException as exc:
        attempt_log.deactivate(token)
        if attempts is not None:
            await attempts.interrupted(
                exc, provider=getattr(provider, "name", "unknown"), elapsed_ms=_elapsed_ms(started)
            )
        raise
    attempt_log.deactivate(token)
    recorded = await record_response(
        ctx,
        request,
        response,
        elapsed_ms=_elapsed_ms(started),
        component=component,
        attempts=attempts,
    )
    ctx.budget.charge(float(recorded.cost_usd))
    return response


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def step_entry(
    ctx: CallContext,
    *,
    kind: str,
    provider: str,
    model: str,
    quantity: Decimal | float,
    unit: str,
    unit_price_usd: Decimal | float,
    cost_usd: Decimal | float,
    status: str = STATUS_OK,
    error: str | None = None,
    latency_ms: int | None = None,
    response_id: str | None = None,
    endpoint: str | None = None,
    params: dict[str, Any] | None = None,
    response: dict[str, Any] | None = None,
    component: str | None = None,
) -> LedgerEntry:
    """The ledger entry of a non-token paid step (an Azure DI analysis, a SAM 3 prediction):
    ``quantity`` of ``unit`` at ``unit_price_usd``, costing ``cost_usd`` as metered."""
    return LedgerEntry(
        study_id=ctx.study_id,
        run_id=ctx.run_id,
        activity=ctx.activity,
        provider=provider,
        model=model,
        latency_ms=latency_ms,
        kind=kind,
        status=status,
        error=None if error is None else error[:MAX_ERROR],
        stage=ctx.stage,
        revision=ctx.revision,
        activity_attempt=ctx.activity_attempt,
        component=component or caller_component(2),
        entity_type=ctx.entity_type,
        entity_id=ctx.entity_id,
        requested_model=model,
        endpoint=endpoint,
        response_id=response_id,
        request_params=dict(params or {}),
        quantity=Decimal(str(quantity)),
        unit=unit,
        unit_price_usd=Decimal(str(unit_price_usd)),
        cost_usd=Decimal(str(cost_usd)),
        elapsed_ms=latency_ms,
        request_payload=None
        if params is None
        else {
            "study_id": str(ctx.study_id),
            "activity": ctx.activity,
            "entity": {"type": ctx.entity_type, "id": _str(ctx.entity_id)},
            "kind": kind,
            "provider": provider,
            "model": model,
            "params": params,
        },
        response_payload=response,
    )
