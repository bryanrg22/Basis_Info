"""What the API asks of Temporal, behind a protocol (S2_SPEC section 7).

:class:`WorkflowService` is the API's only view of Temporal: start a study's workflow,
describe it, query its progress, ask it to cancel or to retry a failed stage, and check
that Temporal answers.
:class:`TemporalWorkflowService` implements it with a ``temporalio`` client; API tests use
an in-memory fake (``tests/workflowtest_support.py``), so they run without a server.

Decisions are deliberately not here: the API never sends them to Temporal. It writes the
review and an outbox row in one transaction, and ``basis.relay`` delivers the update.

Errors are reduced to six exceptions the routes map to problems:
:class:`WorkflowNotFoundError` (404), :class:`WorkflowNotRunningError` (409),
:class:`RetryRefusedError` (409), :class:`RestartRefusedError` (409),
:class:`ResumeRefusedError` (409) and :class:`WorkflowUnavailableError` (503).

Restarting (``POST /v1/studies/{id}/restart``, docs/api/GATE_DRAFTS_AND_RESUME.md): the one
workflow id per study and ``REJECT_DUPLICATE`` mean a cancelled (or terminated, timed-out,
failed-before-v0.9) study can never be started again by ``start_study``: Temporal refuses a
new execution under an id whose last execution closed, whatever the outcome.
:meth:`WorkflowService.restart_study` starts one under the same id with
``ALLOW_DUPLICATE_FAILED_ONLY``: allowed only when the previous execution closed as failed,
cancelled, terminated or timed out (or none exists), refused while one runs or after one
completed (:class:`RestartRefusedError` with that status). The id stays ``study-{id}``, so the
study row's ``workflow_id``, the relay's routing and the cancel and retry routes keep working;
the new execution gets its own run id and ``runs`` row. Every call
is bounded by ``call_timeout``: the SDK retries ``UNAVAILABLE`` internally for about ten
seconds (measured against the dev server), which is too long to hold an API request.

Resuming (``POST .../reopen``, ``POST .../revisions/{n}/restore``; docs/api/REVISIONS.md): a
completed execution cannot be continued (Temporal refuses signals and updates to a closed
one), so :meth:`WorkflowService.resume_study` starts a **new execution under the same id**
with id-reuse ``ALLOW_DUPLICATE`` (the only policy that admits an id whose last execution
completed) and id-conflict ``FAIL``: a running execution refuses the start
(:class:`ResumeRefusedError`), which is what makes two concurrent reopens admit exactly one.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Protocol

from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import (
    Client,
    WorkflowHandle,
    WorkflowQueryFailedError,
    WorkflowUpdateFailedError,
)
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from basis.temporal.names import (
    RETRY_UPDATE,
    STATUS_QUERY,
    STUDY_WORKFLOW,
    study_workflow_id,
)
from basis.workflow.contracts import RetryAck, RetryRequest, StudyStatusView, StudyWorkflowInput
from basis.workflow.origin import Origin, cancel_reason

DEFAULT_CALL_TIMEOUT_S: Final = 5.0
# Closed executions that did not complete. REJECT_DUPLICATE never re-runs them, so a start
# must not answer with one as if the study were running (EVAL_REPORT section 23).
ENDED_UNSUCCESSFULLY: Final = frozenset({"FAILED", "TERMINATED", "TIMED_OUT", "CANCELED"})


class WorkflowServiceError(Exception):
    """Base class; the message is safe to show to an API client."""


class WorkflowNotFoundError(WorkflowServiceError):
    """Temporal has no workflow with that id."""


class WorkflowNotRunningError(WorkflowServiceError):
    """The workflow exists but has closed (completed, failed, cancelled, terminated)."""


class WorkflowUnavailableError(WorkflowServiceError):
    """Temporal could not be reached or did not answer in time."""


class RetryRefusedError(WorkflowServiceError):
    """The workflow refused the ``retry`` update: no stage has failed (409)."""


class RestartRefusedError(WorkflowServiceError):
    """A new execution cannot start under the study's id: the last one is ``RUNNING`` (cancel
    it first) or ``COMPLETED`` (the study is done); ``status`` says which (409)."""

    def __init__(self, message: str, *, status: str) -> None:
        super().__init__(message)
        self.status = status


class ResumeRefusedError(WorkflowServiceError):
    """A new execution cannot start under the study's id because one is running (a
    concurrent reopen or restore won, or the completed execution is still closing);
    ``status`` is the running execution's (409)."""

    def __init__(self, message: str, *, status: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class RetryAccepted:
    stage: str
    revision: int
    already_requested: bool


@dataclass(frozen=True, slots=True)
class WorkflowRef:
    workflow_id: str
    run_id: str


@dataclass(frozen=True, slots=True)
class WorkflowDescription:
    workflow_id: str
    run_id: str
    status: str  # RUNNING, COMPLETED, FAILED, CANCELED, TERMINATED, CONTINUED_AS_NEW, TIMED_OUT


def ensure_not_ended_unsuccessfully(described: WorkflowDescription) -> None:
    """Raise :class:`WorkflowNotRunningError` when ``described`` closed without completing:
    starting the study again would otherwise answer 202 with an execution that is over."""
    if described.status in ENDED_UNSUCCESSFULLY:
        raise WorkflowNotRunningError(
            f"Workflow {described.workflow_id} ended {described.status.lower()} and is not "
            "started again; its run is kept for investigation."
        )


class WorkflowService(Protocol):
    async def start_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        """Start ``study-{id}``; if it already exists (running or completed), return it;
        ``WorkflowNotRunningError`` if it ended any other way (failed, terminated, ...)."""
        ...

    async def restart_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        """Start a new execution of ``study-{id}`` after the last one closed without
        completing (``ALLOW_DUPLICATE_FAILED_ONLY``); ``RestartRefusedError`` while one runs
        or after one completed."""
        ...

    async def resume_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        """Start a new execution of ``study-{id}`` at a review gate (``workflow_input.resume``)
        over a closed one, whatever its outcome (``ALLOW_DUPLICATE``); ``ResumeRefusedError``
        while one runs."""
        ...

    async def describe(self, workflow_id: str) -> WorkflowDescription: ...

    async def query_status(self, workflow_id: str) -> StudyStatusView: ...

    async def cancel(self, workflow_id: str, reason: str, origin: Origin | None = None) -> None:
        """Request Temporal cancellation (the execution closes ``CANCELED``, so ``restart``
        can run the study again); ``WorkflowNotRunningError`` if it has closed. ``origin``:
        the request asking for it, sent in the cancellation's reason (EVAL_REPORT 166)."""
        ...

    async def retry(self, workflow_id: str, request: RetryRequest | None = None) -> RetryAccepted:
        """Update ``retry``: run the failed stage again. ``RetryRefusedError`` when no
        stage has failed, ``WorkflowNotRunningError`` if the workflow has closed. ``request``:
        the request asking for it, the update's argument (EVAL_REPORT 166)."""
        ...

    async def check(self) -> None:
        """Raise if Temporal does not answer (health check)."""
        ...


class TemporalWorkflowService:
    def __init__(
        self,
        client: Client,
        *,
        task_queue: str,
        call_timeout: float = DEFAULT_CALL_TIMEOUT_S,
    ) -> None:
        self.client = client
        self.task_queue = task_queue
        self.call_timeout = call_timeout

    @property
    def _rpc_timeout(self) -> timedelta:
        return timedelta(seconds=self.call_timeout)

    async def start_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        workflow_id = study_workflow_id(workflow_input.study_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                handle: WorkflowHandle[object, object] = await self.client.start_workflow(
                    STUDY_WORKFLOW,
                    workflow_input,
                    id=workflow_id,
                    task_queue=self.task_queue,
                    # At most one execution per study: a second start while it runs
                    # returns the running one; a closed one is never re-run by accident.
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    rpc_timeout=self._rpc_timeout,
                )
        except WorkflowAlreadyStartedError:
            # REJECT_DUPLICATE: the study's workflow has already closed. Starting is
            # idempotent, so answer with the execution that exists if it completed.
            described = await self.describe(workflow_id)
            ensure_not_ended_unsuccessfully(described)
            return WorkflowRef(workflow_id=workflow_id, run_id=described.run_id)
        except Exception as exc:
            raise _unavailable(exc) from exc
        run_id = handle.result_run_id or handle.run_id
        if run_id is None:  # pragma: no cover - the SDK always sets it after a start
            raise WorkflowUnavailableError("Temporal did not return a run id.")
        return WorkflowRef(workflow_id=workflow_id, run_id=run_id)

    async def restart_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        workflow_id = study_workflow_id(workflow_input.study_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                handle: WorkflowHandle[object, object] = await self.client.start_workflow(
                    STUDY_WORKFLOW,
                    workflow_input,
                    id=workflow_id,
                    task_queue=self.task_queue,
                    # A second execution under the study's id only over a closed one that
                    # did not complete; a running or completed one refuses the start.
                    id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
                    rpc_timeout=self._rpc_timeout,
                )
        except WorkflowAlreadyStartedError:
            described = await self.describe(workflow_id)
            raise RestartRefusedError(
                f"Workflow {workflow_id} is {described.status.lower()}; a study is restarted "
                "only after its execution was cancelled, terminated, timed out or failed.",
                status=described.status,
            ) from None
        except Exception as exc:
            raise _unavailable(exc) from exc
        run_id = handle.result_run_id or handle.run_id
        if run_id is None:  # pragma: no cover - the SDK always sets it after a start
            raise WorkflowUnavailableError("Temporal did not return a run id.")
        return WorkflowRef(workflow_id=workflow_id, run_id=run_id)

    async def resume_study(self, workflow_input: StudyWorkflowInput) -> WorkflowRef:
        if workflow_input.resume is None:
            raise ValueError("a resumed execution needs workflow_input.resume")
        workflow_id = study_workflow_id(workflow_input.study_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                handle: WorkflowHandle[object, object] = await self.client.start_workflow(
                    STUDY_WORKFLOW,
                    workflow_input,
                    id=workflow_id,
                    task_queue=self.task_queue,
                    # Over any closed execution (the completed one): a new revision at a
                    # gate; a running one refuses the start, so concurrent reopens admit one.
                    id_conflict_policy=WorkflowIDConflictPolicy.FAIL,
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
                    rpc_timeout=self._rpc_timeout,
                )
        except WorkflowAlreadyStartedError:
            described = await self.describe(workflow_id)
            raise ResumeRefusedError(
                f"Workflow {workflow_id} is {described.status.lower()}; a study is reopened or "
                "restored only while no execution of it runs.",
                status=described.status,
            ) from None
        except Exception as exc:
            raise _unavailable(exc) from exc
        run_id = handle.result_run_id or handle.run_id
        if run_id is None:  # pragma: no cover - the SDK always sets it after a start
            raise WorkflowUnavailableError("Temporal did not return a run id.")
        return WorkflowRef(workflow_id=workflow_id, run_id=run_id)

    async def describe(self, workflow_id: str) -> WorkflowDescription:
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                description = await handle.describe(rpc_timeout=self._rpc_timeout)
        except Exception as exc:
            raise _mapped(exc, workflow_id) from exc
        status = description.status.name if description.status is not None else "UNKNOWN"
        return WorkflowDescription(
            workflow_id=workflow_id, run_id=description.run_id, status=status
        )

    async def query_status(self, workflow_id: str) -> StudyStatusView:
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                view: StudyStatusView = await handle.query(
                    STATUS_QUERY, result_type=StudyStatusView, rpc_timeout=self._rpc_timeout
                )
        except WorkflowQueryFailedError as exc:
            raise WorkflowUnavailableError(f"The workflow could not answer: {exc.message}") from exc
        except Exception as exc:
            raise _mapped(exc, workflow_id) from exc
        return view

    async def cancel(self, workflow_id: str, reason: str, origin: Origin | None = None) -> None:
        """Temporal's cancellation request, not the ``cancel_study`` signal.

        The signal (what this sent before EVAL_REPORT 76) let the workflow return normally,
        so the execution closed ``COMPLETED`` with outcome ``cancelled``, and ``restart``,
        which needs an execution that closed without completing (and starts under
        ``ALLOW_DUPLICATE_FAILED_ONLY``), refused it: a study cancelled from the app could
        never run again. A cancellation request is Temporal's standard way to stop a
        workflow: the workflow catches ``CancelledError``, stops its work, records the run's
        end and re-raises, and the execution closes ``CANCELED``. ``reason`` goes into the
        history's cancel-request event; the API records it on the study's timeline too.

        The execution is described first: Temporal accepts a cancellation request for an
        execution that has already closed, completed or cancelled, and ignores it (measured
        on the dev server and the time-skipping server, EVAL_REPORT 76), so only the status
        tells the API to answer 409 ``workflow-closed``. An execution that closes between
        the two calls gets a request it ignores: the answer is 202 for a study that is
        stopped either way. A second request while the first is being handled is accepted.

        With ``origin`` the reason sent is JSON with the engineer's reason and the request
        (:func:`basis.workflow.origin.cancel_reason`): a cancellation carries a reason string
        and nothing else, and the workflow reads the request from it (EVAL_REPORT 166).
        """
        described = await self.describe(workflow_id)  # WorkflowNotFoundError when unknown
        if described.status != "RUNNING":
            raise WorkflowNotRunningError(
                f"Workflow {workflow_id} is {described.status.lower()}, not running."
            )
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                await handle.cancel(
                    reason=reason if origin is None else cancel_reason(reason, origin),
                    rpc_timeout=self._rpc_timeout,
                )
        except Exception as exc:
            raise _mapped(exc, workflow_id) from exc

    async def retry(self, workflow_id: str, request: RetryRequest | None = None) -> RetryAccepted:
        handle = self.client.get_workflow_handle(workflow_id)
        try:
            async with asyncio.timeout(self.call_timeout):
                if request is None:
                    ack: RetryAck = await handle.execute_update(
                        RETRY_UPDATE, result_type=RetryAck, rpc_timeout=self._rpc_timeout
                    )
                else:
                    ack = await handle.execute_update(
                        RETRY_UPDATE, request, result_type=RetryAck, rpc_timeout=self._rpc_timeout
                    )
        except WorkflowUpdateFailedError as exc:
            cause = exc.cause
            message = cause.message if isinstance(cause, ApplicationError) else str(exc)
            raise RetryRefusedError(f"The study cannot be retried: {message}.") from exc
        except Exception as exc:
            mapped = _mapped(exc, workflow_id)
            if not isinstance(mapped, WorkflowNotFoundError):
                raise mapped from exc
            described = await self.describe(workflow_id)
            raise WorkflowNotRunningError(
                f"Workflow {workflow_id} is {described.status.lower()}, not running."
            ) from exc
        return RetryAccepted(
            stage=ack.stage, revision=ack.revision, already_requested=ack.already_requested
        )

    async def check(self) -> None:
        try:
            async with asyncio.timeout(self.call_timeout):
                await self.client.workflow_service.describe_namespace(
                    DescribeNamespaceRequest(namespace=self.client.namespace),
                    timeout=self._rpc_timeout,
                )
        except Exception as exc:
            raise _unavailable(exc) from exc


def _unavailable(exc: BaseException) -> WorkflowUnavailableError:
    if isinstance(exc, TimeoutError):
        return WorkflowUnavailableError("Temporal did not answer in time.")
    return WorkflowUnavailableError(f"Temporal is unavailable ({type(exc).__name__}).")


def _mapped(exc: BaseException, workflow_id: str) -> WorkflowServiceError:
    if isinstance(exc, RPCError) and exc.status == RPCStatusCode.NOT_FOUND:
        return WorkflowNotFoundError(f"Temporal has no workflow {workflow_id}.")
    return _unavailable(exc)
