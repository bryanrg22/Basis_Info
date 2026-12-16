"""What made the study's workflow do what it does next: the API request, and its user, or the
system (EVAL_REPORT 166, docs/api/STUDY_TRACE.md section 10).

One id ties an engineer's request to everything it caused: the API's request id
(``X-Request-Id``, bound by :class:`basis.api.middleware.RequestIdMiddleware`), which every API
log line, every problem response and every ``study_events`` row the API writes already
carries. It enters the workflow as data the workflow branches on: the start's input
(``StudyWorkflowInput.request_id``/``requested_by``), each decision (``Decision.request_id``,
from the outbox payload the review route wrote), the ``retry`` update's argument
(:class:`~basis.workflow.contracts.RetryRequest`) and the cancellation's reason
(:func:`cancel_reason`). From the workflow it reaches every activity the way Temporal's own
context propagation does it (the ``context_propagation`` sample and the OpenTelemetry
``TracingInterceptor`` of the Python SDK): a header on each scheduled activity, written by a
workflow outbound interceptor from a ``ContextVar`` (:data:`CURRENT`) and read by the
activity's inbound interceptor (``basis.worker.interceptors``), which binds it into the log
context, where the timeline (``study_events.request_id``) and the ledger
(``llm_calls.api_request_id``/``user_id``) read it.

A ``ContextVar`` and not one attribute of the workflow: an asyncio task copies the context it
is created in, so a photo still being analysed in the background for the start keeps the
start's request when an engineer's approval moves the lifecycle on, and the next stage gets the
approval's. This module is imported by the workflow through the sandbox's pass-through (one
``ContextVar`` object for the workflow and the interceptor) and imports only the standard
library, pydantic and the SDK.

An execution that no request started (no ``request_id`` in its input: a test, a script, a
scheduler) says so: its origin is ``system``. An execution recorded before patch
``request-origin-v1`` sets nothing and adds no header, so its command sequence is unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from temporalio import workflow
from temporalio.api.common.v1 import Payload
from temporalio.worker import (
    StartActivityInput,
    StartLocalActivityInput,
    WorkflowInboundInterceptor,
    WorkflowOutboundInterceptor,
)

#: The activity header that carries the origin (a JSON payload of :class:`Origin`).
HEADER: Final = "basis-origin"
API: Final = "api"
SYSTEM: Final = "system"


class Origin(BaseModel):
    """``kind`` ``api``: an API request (``request_id``, its user ``user_id``; the id is null
    only for a request recorded before the id was carried, such as a decision queued in the
    outbox before the deploy); ``system``: no request (nothing to name)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["api", "system"]
    request_id: str | None = None
    user_id: str | None = None

    @classmethod
    def of(cls, request_id: str | None, user_id: str | None = None) -> Origin:
        """``api`` when there is a request id, else ``system``."""
        if request_id:
            return cls(kind=API, request_id=request_id, user_id=user_id)
        return cls(kind=SYSTEM)

    def log_fields(self) -> dict[str, Any]:
        """The fields bound into the log context (``basis.obs.logging``)."""
        fields: dict[str, Any] = {"origin": self.kind}
        if self.request_id is not None:
            fields["request_id"] = self.request_id
        if self.user_id is not None:
            fields["user_id"] = self.user_id
        return fields


#: The origin of what the current workflow task schedules; unset (None) in an execution
#: recorded before patch ``request-origin-v1``.
CURRENT: ContextVar[Origin | None] = ContextVar("basis_workflow_origin", default=None)


def cancel_reason(reason: str, origin: Origin) -> str:
    """The reason sent with a cancellation request: JSON with the engineer's reason and the
    request (Temporal's cancellation carries a reason string and nothing else)."""
    return json.dumps(
        {"reason": reason, **origin.model_dump(exclude={"kind"}, exclude_none=True)},
        sort_keys=True,
    )


def from_cancel_reason(text: str | None) -> Origin:
    """The origin of a cancellation from its reason: the request :func:`cancel_reason` wrote,
    else ``system`` (a cancellation from the Temporal UI or CLI, or an API before the change,
    names no request)."""
    if not text:
        return Origin.of(None)
    try:
        value = json.loads(text)
    except ValueError:
        return Origin.of(None)
    if not isinstance(value, Mapping):
        return Origin.of(None)
    request_id, user_id = value.get("request_id"), value.get("user_id")
    return Origin.of(
        request_id if isinstance(request_id, str) else None,
        user_id if isinstance(user_id, str) else None,
    )


def to_header(origin: Origin, converter: Any) -> Payload:
    payload: Payload = converter.to_payloads([origin])[0]
    return payload


def from_headers(headers: Mapping[str, Payload], converter: Any) -> Origin | None:
    """The origin a header carries; None when there is none or it does not parse (an activity
    scheduled by an execution recorded before the patch)."""
    payload = headers.get(HEADER)
    if payload is None:
        return None
    try:
        decoded = converter.from_payloads([payload], [Origin])[0]
    except (ValidationError, ValueError, TypeError, RuntimeError):
        # The SDK's converter raises RuntimeError("Failed parsing") on data that is not JSON.
        return None
    return decoded if isinstance(decoded, Origin) else None


class OriginWorkflowInbound(WorkflowInboundInterceptor):
    """Wraps the workflow's outbound calls so each scheduled activity carries the origin."""

    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        super().init(_OriginWorkflowOutbound(outbound))


class _OriginWorkflowOutbound(WorkflowOutboundInterceptor):
    def start_activity(self, input: StartActivityInput) -> workflow.ActivityHandle[Any]:
        _with_header(input)
        return super().start_activity(input)

    def start_local_activity(self, input: StartLocalActivityInput) -> workflow.ActivityHandle[Any]:
        _with_header(input)
        return super().start_local_activity(input)


def _with_header(input: StartActivityInput | StartLocalActivityInput) -> None:
    origin = CURRENT.get()
    if origin is None:
        return  # an execution recorded before the patch: no header, as it had none
    input.headers = {**input.headers, HEADER: to_header(origin, workflow.payload_converter())}


__all__ = [
    "API",
    "CURRENT",
    "HEADER",
    "SYSTEM",
    "Origin",
    "OriginWorkflowInbound",
    "cancel_reason",
    "from_cancel_reason",
    "from_headers",
    "to_header",
]
