"""Every attempt of a model call is one ledger row (EVAL_REPORT 168, ``basis.llm.attempts``).

The real OpenAI, Azure OpenAI and Anthropic providers (the official SDKs, built by their own
``from_settings``, so the SDK's retry setting is the one production uses) run over a mock
HTTP transport, through the provider pool and :func:`call_model`, with a memory recorder. For
every way an attempt can end, the rows are counted against the HTTP requests sent: one row an
attempt, linked by ``logical_call_id``, numbered from 1, with what followed each, how each
failed, its status, and a cost only where the provider reported usage. Nothing leaves the
process; no key is real.
"""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from classifytest_support import component, make_store
from llmtest_support import (
    ANSWER_COST,
    Host,
    Waits,
    claude,
    completion,
    pool,
    request,
    settings,
)

from basis.activities.deps import Deps
from basis.classify.residual import DEFAULT_LIMITS, LoopLimits, run_residual
from basis.classify.router import RESIDUAL_ALLOWLIST
from basis.classify.tools import build_tools
from basis.config import Settings
from basis.llm import Budget, ScriptedProvider
from basis.llm.anthropic_provider import AnthropicProvider
from basis.llm.attempts import ERROR_KINDS, error_kind
from basis.llm.call import CallContext, call_model
from basis.llm.errors import (
    ProviderAccountError,
    ProviderBadResponse,
    ProviderConfigError,
    ProviderRateLimited,
    ProviderRequestRejected,
    ProviderUnavailable,
)
from basis.llm.pool import ProviderPool
from basis.llm.provider import ChatRequest, Usage
from basis.llm.providers import AzureOpenAIProvider, OpenAIProvider
from basis.llm.recorder import (
    CallRecord,
    LedgerEntry,
    MemoryRecorder,
    ledger_columns,
    records_attempts,
)


def context(recorder: Any = None, budget: float = 10.0) -> CallContext:
    return CallContext(
        study_id=uuid.uuid4(),
        run_id=uuid.uuid4(),
        activity="probe",
        budget=Budget(remaining_usd=budget),
        recorder=recorder or MemoryRecorder(),
    )


def rows(ctx: CallContext) -> list[CallRecord]:
    return list(ctx.recorder.records)  # type: ignore[attr-defined]


def shape(records: list[CallRecord]) -> list[tuple[Any, ...]]:
    """(attempt, provider, status, followed_by, error_kind, http_status, developer_only)."""
    out = []
    for r in records:
        e = r.entry
        assert e.attempt is not None
        out.append(
            (
                e.attempt.call_attempt,
                e.provider,
                e.status,
                e.attempt.followed_by,
                e.error_kind,
                e.http_status,
                e.developer_only,
            )
        )
    return out


def assert_one_call(records: list[CallRecord]) -> None:
    """The invariants every logical call's rows hold: one id, numbered 1..n in order, one
    final row and it is the last, developer-only rows cost 0 and are never ok."""
    ids = {r.entry.attempt.logical_call_id for r in records if r.entry.attempt}
    assert len(ids) == 1 and all(r.entry.attempt for r in records)
    assert [r.entry.attempt.call_attempt for r in records] == list(  # type: ignore[union-attr]
        range(1, len(records) + 1)
    )
    finals = [r for r in records if r.entry.attempt.followed_by is None]  # type: ignore[union-attr]
    assert finals == [records[-1]]
    for r in records:
        if r.entry.developer_only:
            assert r.cost_usd == 0 and r.status != "ok"
    columns = [ledger_columns(r) for r in records]
    assert {c["logical_call_id"] for c in columns} == ids


# --------------------------------------------------------------------------- every path


async def test_a_clean_call_is_one_row_attempt_one_as_before() -> None:
    """The regression: an answered call is one row, priced as before, charged once."""
    a, b = Host(completion()), Host(completion())
    ctx = context()
    await call_model(pool(a, b), request(), ctx)
    [record] = rows(ctx)
    assert shape([record]) == [(1, "azure", "ok", None, None, None, False)]
    assert record.cost_usd == ANSWER_COST and ctx.budget.calls == 1
    assert (a.sent, b.sent) == (1, 0)


async def test_a_429_then_an_answer_is_two_rows() -> None:
    a, b = Host(429, completion()), Host(completion())
    waits = Waits()
    ctx = context()
    await call_model(pool(a, b, waits), request(), ctx)
    records = rows(ctx)
    assert shape(records) == [
        (1, "azure", "error", "retry", "rate_limited", 429, True),
        (2, "azure", "ok", None, None, None, False),
    ]
    assert_one_call(records)
    assert sum(r.cost_usd for r in records) == ANSWER_COST and ctx.budget.calls == 1
    assert a.sent == 2 and len(waits.sleeps) == 1
    # The retried attempt says where and with what it was sent, and how long it took.
    first = records[0].entry
    assert first.endpoint and first.request_params.get("target_model") == "dep"
    assert first.latency_ms is not None


async def test_a_5xx_then_an_answer_is_two_rows() -> None:
    a, b = Host(503, completion()), Host(completion())
    ctx = context()
    await call_model(pool(a, b), request(), ctx)
    assert shape(rows(ctx)) == [
        (1, "azure", "error", "retry", "server_error", 503, True),
        (2, "azure", "ok", None, None, None, False),
    ]


async def test_a_fallback_is_three_rows_across_both_hosts() -> None:
    a, b = Host(429, 429), Host(completion())
    ctx = context()
    await call_model(pool(a, b), request(), ctx)
    records = rows(ctx)
    assert shape(records) == [
        (1, "azure", "error", "retry", "rate_limited", 429, True),
        (2, "azure", "error", "fallback", "rate_limited", 429, True),
        (3, "openai", "ok", None, None, None, False),
    ]
    assert_one_call(records)
    assert (a.sent, b.sent) == (2, 1)


async def test_every_host_failing_is_four_rows_and_the_last_ends_the_call() -> None:
    """Before: four HTTP requests and no row at all."""
    a, b = Host(503), Host(502)
    ctx = context()
    with pytest.raises(ProviderUnavailable):
        await call_model(pool(a, b), request(), ctx)
    records = rows(ctx)
    assert shape(records) == [
        (1, "azure", "error", "retry", "server_error", 503, True),
        (2, "azure", "error", "fallback", "server_error", 503, True),
        (3, "openai", "error", "retry", "server_error", 502, True),
        (4, "openai", "error", None, "server_error", 502, True),
    ]
    assert_one_call(records)
    assert a.sent + b.sent == 4 == len(records)
    assert sum(r.cost_usd for r in records) == 0 and ctx.budget.calls == 0


@pytest.mark.parametrize(
    ("answer", "raised", "kind", "status"),
    [
        (httpx2.ReadTimeout("slow"), ProviderUnavailable, "timeout", None),
        (httpx2.ConnectError("refused"), ProviderUnavailable, "connection", None),
        (400, ProviderConfigError, "config", 400),
        (401, ProviderAccountError, "account", 401),
        (413, ProviderRequestRejected, "rejected", 413),
        (408, ProviderUnavailable, "unavailable", 408),
    ],
)
async def test_a_failure_with_no_usage_is_one_developer_row(
    answer: Any, raised: type[Exception], kind: str, status: int | None
) -> None:
    """Before: no row. Now one, for developers only, at cost 0; not retried, not charged."""
    a, b = Host(answer), Host(completion())
    ctx = context()
    with pytest.raises(raised):
        await call_model(pool(a, b), request(), ctx)
    [record] = rows(ctx)
    assert shape([record]) == [(1, "azure", "error", None, kind, status, True)]
    assert record.cost_usd == 0 and ctx.budget.calls == 0
    assert record.entry.error and record.entry.latency_ms is not None
    assert a.sent == 1 and b.sent == 0


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (completion(content="", refusal="I cannot"), "refusal"),
        (completion("not json"), "bad_response"),
    ],
)
async def test_an_unusable_answer_is_one_priced_row_a_firm_sees(body: Any, kind: str) -> None:
    """As before 168 (the row was written and charged), now with its attempt and kind."""
    a, b = Host(body), Host(completion())
    ctx = context()
    with pytest.raises(ProviderBadResponse):
        await call_model(pool(a, b), request(), ctx)
    [record] = rows(ctx)
    assert shape([record]) == [(1, "azure", "error", None, kind, None, False)]
    assert record.cost_usd == ANSWER_COST and ctx.budget.calls == 1


async def test_anthropic_overloaded_then_an_answer_and_a_refusal() -> None:
    waits = Waits()
    host = Host(529, claude(), claude(stop="refusal"))
    provider = AnthropicProvider.from_settings(
        settings(), http_client=host.client(), sleep=waits.sleep
    )
    assert provider is not None
    ctx = context()
    await call_model(provider, request("claude-sonnet-4-5"), ctx)
    with pytest.raises(ProviderBadResponse):
        await call_model(provider, request("claude-sonnet-4-5"), ctx)
    first, second, refused = rows(ctx)
    assert shape([first, second]) == [
        (1, "anthropic", "error", "retry", "server_error", 529, True),
        (2, "anthropic", "ok", None, None, None, False),
    ]
    assert_one_call([first, second])
    assert shape([refused]) == [(1, "anthropic", "error", None, "refusal", None, False)]
    assert refused.cost_usd > 0
    assert refused.entry.attempt.logical_call_id != first.entry.attempt.logical_call_id  # type: ignore[union-attr]


# --------------------------------------------------------------------------- cancellation


async def test_a_call_cancelled_in_flight_is_a_cancelled_row() -> None:
    """The caller's deadline (the classifier loop's ``asyncio.timeout``, Temporal cancelling
    an activity) cancels the request in flight: before, no row."""
    started = asyncio.Event()

    async def slow(request: httpx2.Request) -> httpx2.Response:
        started.set()
        await asyncio.sleep(30)
        return httpx2.Response(200, json=completion())

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(slow))
    provider = OpenAIProvider.from_settings(settings(), http_client=client)
    assert provider is not None
    ctx = context()
    task = asyncio.create_task(call_model(provider, request(), ctx))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [record] = rows(ctx)
    assert shape([record]) == [(1, "openai", "cancelled", None, "cancelled", None, True)]
    assert record.cost_usd == 0 and ctx.budget.calls == 0


async def test_a_deadline_still_raises_timeout_error_after_the_row_is_written() -> None:
    async def slow(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        return httpx2.Response(200, json=completion())

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(slow))
    provider = OpenAIProvider.from_settings(settings(), http_client=client)
    assert provider is not None
    ctx = context()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await call_model(provider, request(), ctx)
    [record] = rows(ctx)
    assert record.status == "cancelled"


async def test_a_cancellation_during_the_retry_wait_numbers_the_unsent_attempt() -> None:
    """Attempt 1 failed with a 429 and its row is written; the call is cancelled while it
    waits to send attempt 2: that attempt's row says cancelled."""
    waiting = asyncio.Event()

    async def wait_forever(seconds: float) -> None:
        waiting.set()
        await asyncio.sleep(30)

    host = Host(429, completion())
    provider = OpenAIProvider.from_settings(
        settings(), http_client=host.client(), sleep=wait_forever
    )
    assert provider is not None
    ctx = context()
    task = asyncio.create_task(call_model(provider, request(), ctx))
    await waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    records = rows(ctx)
    assert shape(records) == [
        (1, "openai", "error", "retry", "rate_limited", 429, True),
        (2, "openai", "cancelled", None, "cancelled", None, True),
    ]
    assert_one_call(records)
    assert host.sent == 1


async def test_an_exception_of_our_own_is_an_internal_row_and_still_raises() -> None:
    ctx = context()
    with pytest.raises(AssertionError, match="exhausted"):
        await call_model(ScriptedProvider([]), request(), ctx)
    [record] = rows(ctx)
    assert (record.status, record.entry.error_kind, record.entry.developer_only) == (
        "error",
        "internal",
        True,
    )


# --------------------------------------------------------------------------- isolation


async def test_concurrent_calls_keep_their_own_attempts() -> None:
    """Calls side by side (photos analysed at once) each number and link their own rows: the
    sink is a context variable, which each task copies."""
    gate = asyncio.Barrier(2)

    class Racing:
        name = "racing"

        def __init__(self) -> None:
            self.inner = {
                "a": OpenAIProvider.from_settings(
                    settings(), http_client=Host(429, completion()).client(), sleep=self.meet
                ),
                "b": OpenAIProvider.from_settings(
                    settings(), http_client=Host(503, completion()).client(), sleep=self.meet
                ),
            }

        async def meet(self, seconds: float) -> None:
            await gate.wait()  # both calls are mid-retry at once, for real

        async def complete(self, request: ChatRequest) -> Any:
            provider = self.inner[request.activity or ""]
            assert provider is not None
            return await provider.complete(request)

    racing = Racing()
    recorder = MemoryRecorder()
    ctx_a, ctx_b = context(recorder), context(recorder)
    ask_a = request().model_copy(update={"activity": "a"})
    ask_b = request().model_copy(update={"activity": "b"})
    await asyncio.gather(call_model(racing, ask_a, ctx_a), call_model(racing, ask_b, ctx_b))
    by_call: dict[uuid.UUID, list[CallRecord]] = {}
    for record in recorder.records:
        assert record.entry.attempt is not None
        by_call.setdefault(record.entry.attempt.logical_call_id, []).append(record)
    assert len(by_call) == 2
    kinds = set()
    for records in by_call.values():
        records.sort(key=lambda r: r.entry.attempt.call_attempt)  # type: ignore[union-attr]
        assert_one_call(records)
        assert {r.entry.study_id for r in records} in ({ctx_a.study_id}, {ctx_b.study_id})
        kinds.add(records[0].entry.error_kind)
    assert kinds == {"rate_limited", "server_error"}


async def test_a_provider_outside_a_recorded_call_reports_nowhere() -> None:
    """No sink in the context: the provider retries as before and writes nothing."""
    host = Host(429, completion())
    provider = OpenAIProvider.from_settings(
        settings(), http_client=host.client(), sleep=Waits().sleep
    )
    assert provider is not None
    assert (await provider.complete(request())).parsed is not None
    assert host.sent == 2


# --------------------------------------------------------------------------- the switch


@pytest.mark.parametrize(
    ("primary", "secondary", "expected_rows"),
    [
        ((completion(),), (completion(),), 1),
        ((429, completion()), (completion(),), 1),
        ((429, 429), (completion(),), 1),
        ((503,), (503,), 0),
        ((httpx2.ReadTimeout("slow"),), (completion(),), 0),
        ((completion("not json"),), (completion(),), 1),
    ],
)
async def test_with_attempts_off_the_ledger_is_as_before(
    primary: tuple[Any, ...], secondary: tuple[Any, ...], expected_rows: int
) -> None:
    """``LLM_LEDGER_ATTEMPTS=off``: the counts the probe measured before 168, no attempt
    columns, nothing developer-only."""
    recorder = MemoryRecorder(records_attempts=False)
    ctx = context(recorder)
    try:
        await call_model(pool(Host(*primary), Host(*secondary)), request(), ctx)
    except Exception:  # noqa: BLE001, S110 - the rows are what is checked
        pass
    assert len(recorder.records) == expected_rows
    for r in recorder.records:
        assert r.entry.attempt is None and not r.entry.developer_only
        assert ledger_columns(r)["logical_call_id"] is None


# --------------------------------------------------------------------------- the writes


class Flaky(MemoryRecorder):
    """Refuses to write developer-only rows (a database that is down for them)."""

    async def record(self, entry: LedgerEntry) -> CallRecord:
        if entry.developer_only:
            raise RuntimeError("database unavailable")
        return await super().record(entry)


async def test_a_lost_developer_row_does_not_fail_the_call_and_leaves_a_visible_hole() -> None:
    """The call still answers; the answer is numbered 2, so the trace sees attempt 1 missing
    (``call_attempt_missing``) instead of a complete one-attempt call."""
    recorder = Flaky()
    ctx = context(recorder)
    await call_model(pool(Host(429, completion()), Host(completion())), request(), ctx)
    [answer] = recorder.records
    assert answer.entry.attempt is not None and answer.entry.attempt.call_attempt == 2


class Broken(MemoryRecorder):
    async def record(self, entry: LedgerEntry) -> CallRecord:
        raise RuntimeError("database unavailable")


async def test_a_row_that_carries_money_still_fails_the_call_when_it_cannot_be_written() -> None:
    """As before 168: spend that cannot be counted is not swallowed."""
    ctx = context(Broken())
    with pytest.raises(RuntimeError, match="database unavailable"):
        await call_model(pool(Host(completion()), Host(completion())), request(), ctx)


async def test_a_priced_failure_still_fails_the_call_when_it_cannot_be_written() -> None:
    """A refusal reported usage: its row carries money, so a failed write is not swallowed
    the way a developer row's is."""
    ctx = context(Broken())
    with pytest.raises(RuntimeError, match="database unavailable"):
        await call_model(
            pool(Host(completion(content="", refusal="no")), Host(completion())), request(), ctx
        )


async def test_a_call_cancelled_on_the_other_host_names_that_host() -> None:
    """The pool fell back to OpenAI and the call was cancelled there: the cancelled row names
    the host that was sending, not the pool."""
    sending = asyncio.Event()

    async def slow(request: httpx2.Request) -> httpx2.Response:
        sending.set()
        await asyncio.sleep(30)
        return httpx2.Response(200, json=completion())

    azure = Host(429)
    other = httpx2.AsyncClient(transport=httpx2.MockTransport(slow))
    waits = Waits()
    first = AzureOpenAIProvider.from_settings(
        settings(), http_client=azure.client(), sleep=waits.sleep
    )
    second = OpenAIProvider.from_settings(settings(), http_client=other, sleep=waits.sleep)
    assert first is not None and second is not None
    ctx = context()
    task = asyncio.create_task(call_model(ProviderPool([first, second]), request(), ctx))
    await sending.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    records = rows(ctx)
    assert shape(records) == [
        (1, "azure", "error", "retry", "rate_limited", 429, True),
        (2, "azure", "error", "fallback", "rate_limited", 429, True),
        (3, "openai", "cancelled", None, "cancelled", None, True),
    ]
    assert_one_call(records)


def test_a_developer_only_entry_is_priced_at_zero_whatever_its_usage() -> None:
    from basis.llm.recorder import price_entry

    entry = LedgerEntry(
        study_id=uuid.uuid4(),
        run_id=None,
        activity="a",
        provider="openai",
        model="no-such-model",
        usage=Usage(input_tokens=10, output_tokens=10),
        status="error",
        developer_only=True,
    )
    cost, row, _version = price_entry(entry)
    assert cost == Decimal("0.000000") and row is None


def test_every_error_kind_is_named() -> None:
    errors: list[BaseException] = [
        asyncio.CancelledError(),
        ValueError("x"),
        ProviderRateLimited("x", status=429),
        ProviderUnavailable("x", status=500),
        ProviderUnavailable("x", status=409),
        ProviderUnavailable("x", cause="timeout"),
        ProviderUnavailable("x", cause="connection"),
        ProviderBadResponse("x"),
        ProviderBadResponse("x", cause="refusal"),
        ProviderRequestRejected("x", provider="p", status=413),
        ProviderConfigError("x"),
        ProviderAccountError("x", provider="p", status=401),
    ]
    kinds = [error_kind(e) for e in errors]
    assert kinds == [
        "cancelled",
        "internal",
        "rate_limited",
        "server_error",
        "unavailable",
        "timeout",
        "connection",
        "bad_response",
        "refusal",
        "rejected",
        "config",
        "account",
    ]
    assert set(kinds) <= set(ERROR_KINDS)


# --------------------------------------------------------------------------- classifier loop


async def residual(provider: Any, limits: Any = None) -> tuple[Any, CallContext]:
    """One residual classification with a ledger, as the assets activity runs it."""
    ctx = context()
    outcome = await run_residual(
        component(),
        provider=provider,
        tools=build_tools("study-1", None, None, make_store()),
        allowlist=RESIDUAL_ALLOWLIST,
        budget=ctx.budget,
        model="gpt-4o-mini",
        system_prompt="s",
        prompt_version="classify/v1",
        study_id="study-1",
        limits=limits or DEFAULT_LIMITS,
        ledger=ctx,
    )
    return outcome, ctx


async def test_the_classifier_loop_records_a_refusal_it_paid_for() -> None:
    """Before EVAL_REPORT 168 the loop recorded only answers: a refusal's tokens were spent
    and never on the ledger. Now it is a priced row a firm sees, charged once."""
    host = Host(completion(content="", refusal="no"))
    provider = OpenAIProvider.from_settings(settings(), http_client=host.client())
    assert provider is not None
    outcome, ctx = await residual(provider)
    assert outcome.reason == "provider_error:ProviderBadResponse"
    [record] = rows(ctx)
    assert shape([record]) == [(1, "openai", "error", None, "refusal", None, False)]
    assert record.cost_usd == ANSWER_COST and ctx.budget.calls == 1
    assert record.component == "basis.classify.residual.run_residual"


async def test_the_classifier_loop_records_each_attempt_of_a_failed_call() -> None:
    host = Host(429, 503)
    provider = OpenAIProvider.from_settings(
        settings(), http_client=host.client(), sleep=Waits().sleep
    )
    assert provider is not None
    outcome, ctx = await residual(provider)
    assert outcome.reason == "provider_error:ProviderUnavailable"
    records = rows(ctx)
    assert shape(records) == [
        (1, "openai", "error", "retry", "rate_limited", 429, True),
        (2, "openai", "error", None, "server_error", 503, True),
    ]
    assert_one_call(records)
    assert ctx.budget.calls == 0 and host.sent == 2


async def test_the_classifier_loop_deadline_is_a_cancelled_row() -> None:
    async def slow(request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(30)
        return httpx2.Response(200, json=completion())

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(slow))
    provider = OpenAIProvider.from_settings(settings(), http_client=client)
    outcome, ctx = await residual(provider, LoopLimits(timeout_s=0.05))
    assert outcome.reason == "timeout"
    [record] = rows(ctx)
    assert shape([record]) == [(1, "openai", "cancelled", None, "cancelled", None, True)]


# --------------------------------------------------------------------------- the setting


@pytest.mark.parametrize("value", [None, "false", "true"])
def test_the_worker_ledger_follows_the_setting_on_by_default(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``LLM_LEDGER_ATTEMPTS`` reaches the recorder the activities write with; unset is on."""
    if value is None:
        monkeypatch.delenv("LLM_LEDGER_ATTEMPTS", raising=False)
    else:
        monkeypatch.setenv("LLM_LEDGER_ATTEMPTS", value)
    deps = Deps(sessionmaker=None, storage=None, bucket="b", settings=Settings(env="test"))  # type: ignore[arg-type]
    assert records_attempts(deps.ledger()) is (value != "false")
