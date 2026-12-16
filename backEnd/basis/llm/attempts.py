"""Every attempt of a model call reaches the ledger (EVAL_REPORT 168).

One call to :func:`basis.llm.call.call_model` can send several HTTP requests: the provider
retries a 429 or 5xx once on the same host (:mod:`basis.llm.providers`,
:mod:`basis.llm.anthropic_provider`), and the pool then moves the call to the other host of
the same model (:mod:`basis.llm.pool`). Before section 168 the ledger kept only the outcome
the caller saw: an answer, or a failure that reported usage. A retried or fallen-back
attempt, a failure that reported none (a 429, a 5xx, a timeout, a refused request) and a
call cancelled in flight wrote no row.

The standard this follows is OpenTelemetry's HTTP client semantic conventions: one span for
each attempt sent over the wire, the resend's ordinal on each (``http.request.resend_count``),
``error.type`` the status code or the exception's type, and a cancellation the caller asked
for not an error. Here each attempt is one ``llm_calls`` row; the rows of one logical call
share ``logical_call_id`` and are numbered by ``call_attempt`` from 1 (resend count + 1);
``followed_by`` says what came after an attempt that did not end the call (``retry`` on the
same host, ``fallback`` to the other host); the row with no ``followed_by`` is the outcome
the caller got.

Who writes which row: whoever swallows an error to try again writes that attempt's row (the
provider's retry, the pool's fallback), through the :class:`AttemptSink` the caller put in
this context variable; the caller writes the final row (:func:`basis.llm.call.call_model`,
the classifier's own loop). With no sink in the context (``LLM_LEDGER_ATTEMPTS=off``, or a
provider used outside a recorded call) the reports are no-ops and nothing changes.

A context variable is how the attempt reaches the ledger without each provider knowing the
study: each asyncio task copies the context it was created in, so concurrent calls (photos
analysed side by side) each see their own sink.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar, Token
from typing import Final, Protocol

from basis.llm.errors import (
    ProviderAccountError,
    ProviderBadResponse,
    ProviderConfigError,
    ProviderError,
    ProviderNotConfigured,
    ProviderRateLimited,
    ProviderRequestRejected,
    ProviderUnavailable,
)

RETRY: Final = "retry"  # the same host, after a wait (the provider's own single retry)
FALLBACK: Final = "fallback"  # the other host of the same model (the pool)
FOLLOWED_BY: Final = (RETRY, FALLBACK)

# ``error_kind`` values (low cardinality, like OpenTelemetry's ``error.type``).
ERROR_KINDS: Final = (
    "rate_limited",  # HTTP 429 (a rate limit, not a dead account)
    "server_error",  # HTTP 5xx
    "unavailable",  # HTTP 408 or 409, or another transient failure with no status
    "timeout",  # the request timed out on our side
    "connection",  # the connection failed
    "bad_response",  # answered, and the answer cannot be used (invalid JSON, truncated)
    "refusal",  # answered with a refusal
    "rejected",  # the provider refused this input (an image it cannot read, 413, a filter)
    "config",  # the provider refused the request as configured (unknown model, parameter)
    "not_configured",  # no configured provider serves the model; nothing was sent
    "account",  # no credit or quota, a bad key or permission
    "provider_error",  # another provider error
    "cancelled",  # the caller cancelled the call (a deadline, an activity cancellation)
    "internal",  # an exception of our own code while making the call
)


class AttemptSink(Protocol):
    """Where the attempts of the logical call running in this context are written."""

    def sending(self, provider: str) -> None:
        """``provider`` is about to send an attempt (names the host of a call that is then
        cancelled or fails outside the provider's error mapping)."""
        ...

    async def superseded(self, error: ProviderError, *, then: str, provider: str) -> None:
        """An attempt failed with ``error`` and the call goes on (``then``: :data:`RETRY` or
        :data:`FALLBACK`): write its row now."""
        ...


_sink: ContextVar[AttemptSink | None] = ContextVar("basis_llm_attempt_sink", default=None)


def activate(sink: AttemptSink | None) -> Token[AttemptSink | None]:
    return _sink.set(sink)


def deactivate(token: Token[AttemptSink | None]) -> None:
    _sink.reset(token)


def current() -> AttemptSink | None:
    return _sink.get()


def sending(provider: str) -> None:
    sink = _sink.get()
    if sink is not None:
        sink.sending(provider)


async def superseded(error: ProviderError, *, then: str, provider: str) -> None:
    """Report an attempt that failed and is followed by another (no-op without a sink)."""
    sink = _sink.get()
    if sink is not None:
        await sink.superseded(error, then=then, provider=provider)


def stamp(
    error: ProviderError,
    *,
    latency_ms: int,
    endpoint: str | None,
    params: dict[str, object] | None,
) -> ProviderError:
    """Fill in what the provider measured for an attempt that failed before it answered
    (an answered failure already carries its own): its latency, where it was sent and with
    what, for the attempt's row."""
    if error.latency_ms is None:
        error.latency_ms = latency_ms
    if error.endpoint is None:
        error.endpoint = endpoint
    if error.request_params is None and params is not None:
        error.request_params = dict(params)
    return error


def error_kind(error: BaseException) -> str:
    """The ledger's ``error_kind`` of a failed attempt (:data:`ERROR_KINDS`)."""
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    if not isinstance(error, ProviderError):
        return "internal"
    if isinstance(error, ProviderNotConfigured):
        return "not_configured"
    if isinstance(error, ProviderConfigError):
        return "config"
    if isinstance(error, ProviderAccountError):
        return "account"
    if isinstance(error, ProviderRequestRejected):
        return "rejected"
    if isinstance(error, ProviderRateLimited):
        return "rate_limited"
    if isinstance(error, ProviderBadResponse):
        return "refusal" if error.cause == "refusal" else "bad_response"
    if isinstance(error, ProviderUnavailable):
        if error.cause in ("timeout", "connection"):
            return str(error.cause)
        if error.status is not None and error.status >= 500:
            return "server_error"
        return "unavailable"
    return "provider_error"
