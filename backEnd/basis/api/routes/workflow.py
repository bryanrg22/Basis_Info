"""The study's Temporal workflow: start, status, cancel (S2_SPEC section 7).

* ``POST /v1/studies/{id}/start`` (engineer). Needs the study's intake with the fields the
  output cannot be produced without (:func:`basis.domain.intake.missing_for_start`: the
  contract price, the closing costs, the land source, the use, the placed-in-service date
  and the state; docs/api/STUDY_RESULT.md), else 422 ``intake-required`` with one
  ``errors`` entry per missing field, and at least one appraisal document whose upload is
  confirmed, else 409 ``appraisal-required``. In one short transaction the study moves
  ``uploading -> extracting`` and records ``workflow_id = study-{id}``; after that
  transaction commits, and with no transaction open, the workflow is started with conflict policy
  ``USE_EXISTING`` and reuse policy ``REJECT_DUPLICATE``. The answer is 202
  ``{workflow_id, run_id}``, and the same 202 on every repeat, with or without the same
  ``Idempotency-Key``, because Temporal returns the existing execution. Once the study
  is past ``extracting`` a repeat only describes the execution: if Temporal no longer
  knows it (for example after namespace retention), the answer is 409
  ``workflow-missing`` rather than a second execution that would redo finished work.

  Why commit first: the database is the source of truth the workflow's activities read,
  so the study must be in ``extracting`` before any workflow can run against it, and no
  row lock or connection is held during the Temporal call. If Temporal is unreachable the
  answer is 503 with the study already in ``extracting``; repeating the request (any key)
  skips straight to the start, so the two converge. Concurrent starts converge too
  (``StudyRepository.mark_started``).
* ``GET /v1/studies/{id}/workflow`` (viewer): Temporal's execution status, the workflow's
  ``status`` query (null when it cannot answer, e.g. no worker is polling) and the
  study's ``runs`` rows. 404 when the study has no workflow.
* ``POST /v1/studies/{id}/cancel`` (owner): a Temporal cancellation request (EVAL_REPORT
  76); the workflow cancels its activities, records the outcome and the execution closes
  ``CANCELED``, which ``restart`` accepts. 404 when there is no workflow, 409 when it has
  already closed.
* ``POST /v1/studies/{id}/retry`` (engineer; EVAL_REPORT section 27): a study whose stage
  failed (``status = failed``: the extraction, assets or export) runs that stage again.
  The ``retry`` update goes straight to the workflow (like the cancellation), whose
  validator refuses it unless a stage has failed (409 ``study-not-failed``); a second
  retry before the stage restarts is accepted with ``already_requested``. 409
  ``workflow-closed`` for an execution that has ended (one that failed before v0.9 cannot
  be resumed: its history ended with the failure).

* ``POST /v1/studies/{id}/restart`` (owner; docs/api/GATE_DRAFTS_AND_RESUME.md): a study
  whose execution closed without completing (cancelled through ``/cancel``, terminated,
  timed out, or failed before v0.9) runs again from its uploads. ``start`` cannot do it:
  the one workflow id per study and ``REJECT_DUPLICATE`` refuse a new execution under an id
  whose last one closed, so a cancelled study was a dead end. The route describes the
  execution first (no transaction open): ``RUNNING`` is 409 ``workflow-running`` (cancel
  first, or ``retry`` a failed stage), ``COMPLETED`` 409 ``study-completed`` (reject a
  review stage to rework a revision), no record (retention) is allowed. Then one short
  transaction resets the row (:meth:`StudyRepository.restart`: ``extracting``, ``revision
  + 1`` so the old rows stay as history and every gate draft for them is stale, the failure
  cleared, ``stage.entered`` and ``study.restarted`` events), and after it commits a new
  execution is started under the same id with ``ALLOW_DUPLICATE_FAILED_ONLY``
  (:meth:`WorkflowService.restart_study`). Two restarts racing: the row lock serializes
  the resets and the second reuses the first's (no second revision bump); one start wins,
  the other is 409 ``workflow-running``, and the row is consistent with the one that runs.
  Temporal unreachable after the reset: 503 with the row reset; the repeat reuses it. The
  study's intake and documents are read as they are now (the intake may have been edited
  since; the new revision prices with it). 404 with no workflow; 409 ``study-archived``.

Every route answers 503 when Temporal is not configured or unreachable. Decisions do not
come through here: ``POST .../decisions`` writes an outbox row that ``basis.relay``
delivers, so they keep working while Temporal is down.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Final

from fastapi import Depends, Request, status

from basis.api.errors import Conflict, FieldError, NotFound, ServiceUnavailable, Unprocessable
from basis.api.routes.common import problems, read_router, write_router
from basis.api.schemas.workflow import (
    CancelIn,
    CancelRequested,
    RestartAccepted,
    RetryRequested,
    StudyWorkflowOut,
    WorkflowProgress,
    WorkflowRunOut,
    WorkflowStarted,
)
from basis.api.users import CurrentUserDep, SessionmakerDep, StudyIdPath, require_study_access
from basis.config import Settings
from basis.db.enums import DocumentKind, OrgRole, Stage, StudyStatus
from basis.db.models import Study
from basis.db.repositories import DocumentRepository, StudyRepository
from basis.db.repositories.study_event import StudyEventRepository, request_id
from basis.db.session import session_scope
from basis.domain.intake import missing_for_start
from basis.errors.codes import E
from basis.temporal.names import study_workflow_id
from basis.temporal.service import (
    ENDED_UNSUCCESSFULLY,
    RestartRefusedError,
    RetryRefusedError,
    WorkflowNotFoundError,
    WorkflowNotRunningError,
    WorkflowRef,
    WorkflowService,
    WorkflowServiceError,
    WorkflowUnavailableError,
    ensure_not_ended_unsuccessfully,
)
from basis.workflow.contracts import ResumeInput, RetryRequest, StudyWorkflowInput
from basis.workflow.origin import Origin

START_ROLE: Final = OrgRole.ENGINEER
READ_ROLE: Final = OrgRole.VIEWER
CANCEL_ROLE: Final = OrgRole.OWNER
RETRY_ROLE: Final = OrgRole.ENGINEER
RESTART_ROLE: Final = OrgRole.OWNER
TEMPORAL_RETRY_AFTER_S: Final = 5
DETAIL_NOT_CONFIGURED: Final = "Temporal is not configured."
DETAIL_NO_WORKFLOW: Final = "The study has no workflow; start it first."

logger = logging.getLogger(__name__)

reads = read_router(tags=["workflow"])
writes = write_router(tags=["workflow"])


def get_workflow_service(request: Request) -> WorkflowService:
    workflows: WorkflowService | None = getattr(request.app.state, "workflows", None)
    if workflows is None:
        raise ServiceUnavailable(
            DETAIL_NOT_CONFIGURED,
            retry_after=TEMPORAL_RETRY_AFTER_S,
            code=E.API_TEMPORAL_NOT_CONFIGURED,
        )
    return workflows


WorkflowServiceDep = Annotated[WorkflowService, Depends(get_workflow_service)]


def as_problem(exc: WorkflowServiceError) -> Exception:
    if isinstance(exc, WorkflowNotFoundError):
        return NotFound(DETAIL_NO_WORKFLOW, code=E.STUDY_NO_WORKFLOW)
    if isinstance(exc, WorkflowNotRunningError):
        return Conflict(str(exc), type_suffix="workflow-closed")
    if isinstance(exc, RetryRefusedError):
        return Conflict(str(exc), type_suffix="study-not-failed")
    if isinstance(exc, RestartRefusedError):
        return restart_refused(exc.status, str(exc))
    if isinstance(exc, WorkflowUnavailableError):
        return ServiceUnavailable(
            str(exc), retry_after=TEMPORAL_RETRY_AFTER_S, code=E.API_TEMPORAL_UNAVAILABLE
        )
    return ServiceUnavailable(  # pragma: no cover
        "Temporal returned an unexpected error.", code=E.API_TEMPORAL_UNAVAILABLE
    )


def restart_refused(execution_status: str, detail: str) -> Conflict:
    """409 for a restart of an execution that is running or completed."""
    if execution_status == "COMPLETED":
        return Conflict(detail, type_suffix="study-completed", code=E.STUDY_RESTART_COMPLETED)
    return Conflict(detail, type_suffix="workflow-running", code=E.STUDY_RESTART_RUNNING)


async def existing_workflow(workflows: WorkflowService, workflow_id: str) -> WorkflowRef:
    try:
        described = await workflows.describe(workflow_id)
    except WorkflowNotFoundError as exc:
        raise Conflict(
            f"Temporal has no record of {workflow_id}, although the study has progressed "
            "past its first stage; it is not started again automatically.",
            type_suffix="workflow-missing",
        ) from exc
    ensure_not_ended_unsuccessfully(described)
    return WorkflowRef(workflow_id=workflow_id, run_id=described.run_id)


def ensure_not_archived(study: Study) -> None:
    if study.status is StudyStatus.ARCHIVED:
        raise Conflict("The study is archived.", type_suffix="study-archived")


def ensure_intake_complete(study: Study) -> None:
    """422 ``intake-required`` naming every field the start needs and lacks (one
    ``errors`` entry each, ``loc`` ``["intake", <field>]``); nothing when the intake is
    complete. The appraisal cannot supply them: its fields are read only after the start."""
    missing = missing_for_start(study.intake)
    if not missing:
        return
    names = ", ".join(m.field for m in missing)
    if study.intake is None:
        detail = (
            "The study has no intake. Set it with PUT /v1/studies/{id}/intake before "
            f"starting; a start needs {names} (docs/api/STUDY_RESULT.md)."
        )
    else:
        detail = (
            f"The study's intake lacks {len(missing)} field(s) a start needs: {names}. "
            "Replace it with PUT /v1/studies/{id}/intake (docs/api/STUDY_RESULT.md)."
        )
    raise Unprocessable(
        detail,
        type_suffix="intake-required",
        errors=[FieldError(loc=["intake", m.field], detail=m.why, type="missing") for m in missing],
    )


def workflow_input(
    study: Study,
    settings: Settings,
    *,
    requested_by: uuid.UUID,
    resume: ResumeInput | None = None,
) -> StudyWorkflowInput:
    """The execution's input from the study and the settings; ``resume`` for a reopened or
    restored study (docs/api/REVISIONS.md). The request that starts it (this request's
    ``X-Request-Id``) and its user ``requested_by`` go with it to every step (EVAL_REPORT 166)."""
    return StudyWorkflowInput(
        study_id=str(study.id),
        org_id=str(study.org_id),
        input_revision=study.revision,
        workflow_version=settings.git_sha,
        budget_usd=settings.study_budget_usd,
        photo_concurrency=settings.photo_concurrency,
        localize_concurrency=settings.localizer_concurrency,
        rooms_gate_waits_for_localization=settings.rooms_gate_waits_for_localization,
        review_reminder_days=settings.review_reminder_days,
        review_deadline_days=settings.review_deadline_days,
        measure_drafts_interior=settings.measure_drafts_interior,
        resume=resume,
        request_id=request_id(),
        requested_by=str(requested_by),
    )


@writes.post(
    "/studies/{study_id}/start",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start the study's workflow (idempotent)",
    description="Needs the study's intake with every field the output requires (422 "
    '`intake-required`, one `errors` entry per missing field: `loc` `["intake", <field>]`) '
    "and one confirmed appraisal upload (409 `appraisal-required`); docs/api/STUDY_RESULT.md.",
    responses=problems(403, 404, 409, 422),
)
async def start_study(
    study_id: StudyIdPath,
    request: Request,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    workflows: WorkflowServiceDep,
) -> WorkflowStarted:
    settings: Settings = request.app.state.settings
    workflow_id = study_workflow_id(study_id)
    async with session_scope(sessionmaker) as session:
        study = (await require_study_access(session, user, study_id, START_ROLE)).study
        ensure_not_archived(study)
        if study.workflow_id is None:
            # The intake first: it is known at creation (POST /studies takes it), the
            # appraisal upload comes after; and it is the check a client without an
            # intake step would otherwise never see.
            ensure_intake_complete(study)
            has_appraisal = await DocumentRepository(session).has_uploaded(
                study.id, DocumentKind.APPRAISAL
            )
            if not has_appraisal:
                raise Conflict(
                    "Upload and confirm at least one appraisal document before starting.",
                    type_suffix="appraisal-required",
                )
            study = await StudyRepository(session).mark_started(
                study.id, workflow_id, study.revision, actor_id=user.id
            )
        past_first_stage = study.current_stage is not Stage.EXTRACTING
        started_input = workflow_input(study, settings, requested_by=user.id)
    try:
        if past_first_stage:
            # The workflow has moved the study on, so it was started. Never start it
            # again: if Temporal has lost it, a new execution would redo finished work.
            ref = await existing_workflow(workflows, workflow_id)
        else:
            ref = await workflows.start_study(started_input)
    except WorkflowServiceError as exc:
        logger.warning(
            "workflow start failed",
            extra={"study_id": str(study_id), "exception_type": type(exc).__name__},
        )
        raise as_problem(exc) from exc
    logger.info(
        "workflow started",
        extra={"study_id": str(study_id), "workflow_id": ref.workflow_id, "run_id": ref.run_id},
    )
    return WorkflowStarted(workflow_id=ref.workflow_id, run_id=ref.run_id)


@reads.get(
    "/studies/{study_id}/workflow",
    summary="The study's workflow: execution status, progress and runs",
    responses=problems(404),
)
async def get_workflow(
    study_id: StudyIdPath,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    workflows: WorkflowServiceDep,
) -> StudyWorkflowOut:
    async with session_scope(sessionmaker) as session:
        study = (await require_study_access(session, user, study_id, READ_ROLE)).study
        if study.workflow_id is None:
            raise NotFound(DETAIL_NO_WORKFLOW, code=E.STUDY_NO_WORKFLOW)
        workflow_id = study.workflow_id
        rows = await StudyRepository(session).runs(study.id)
        runs = [WorkflowRunOut.model_validate(row) for row in rows]
    # No transaction is open during the Temporal calls.
    try:
        described = await workflows.describe(workflow_id)
    except WorkflowServiceError as exc:
        raise as_problem(exc) from exc
    progress: WorkflowProgress | None
    try:
        view = await workflows.query_status(workflow_id)
        progress = WorkflowProgress.model_validate(view.model_dump())
    except WorkflowServiceError as exc:
        # The execution exists (describe answered) but nothing answered the query, e.g.
        # no worker is polling. The rest of the answer is still useful.
        logger.info(
            "workflow status query unanswered",
            extra={"study_id": str(study_id), "exception_type": type(exc).__name__},
        )
        progress = None
    return StudyWorkflowOut(
        workflow_id=described.workflow_id,
        run_id=described.run_id,
        execution_status=described.status,
        status=progress,
        runs=runs,
    )


@writes.post(
    "/studies/{study_id}/cancel",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask the study's workflow to cancel (owner only)",
    responses=problems(403, 404),
)
async def cancel_study(
    study_id: StudyIdPath,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    workflows: WorkflowServiceDep,
    body: CancelIn | None = None,
) -> CancelRequested:
    async with session_scope(sessionmaker) as session:
        study = (await require_study_access(session, user, study_id, CANCEL_ROLE)).study
        if study.workflow_id is None:
            raise NotFound(DETAIL_NO_WORKFLOW, code=E.STUDY_NO_WORKFLOW)
        workflow_id = study.workflow_id
    reason = (body or CancelIn()).reason
    try:
        await workflows.cancel(workflow_id, reason, Origin.of(request_id(), str(user.id)))
    except WorkflowServiceError as exc:
        raise as_problem(exc) from exc
    logger.info(
        "workflow cancel requested", extra={"study_id": str(study_id), "workflow_id": workflow_id}
    )
    async with session_scope(sessionmaker) as session:
        await StudyEventRepository(session).record(
            study_id,
            "study.cancel_requested",
            actor="engineer",
            actor_id=user.id,
            workflow_id=workflow_id,
            detail={"reason": reason},
        )
    return CancelRequested(workflow_id=workflow_id)


@writes.post(
    "/studies/{study_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run a failed stage of the study's workflow again (engineer)",
    responses=problems(403, 404),
)
async def retry_study(
    study_id: StudyIdPath,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    workflows: WorkflowServiceDep,
) -> RetryRequested:
    async with session_scope(sessionmaker) as session:
        study = (await require_study_access(session, user, study_id, RETRY_ROLE)).study
        ensure_not_archived(study)
        if study.workflow_id is None:
            raise NotFound(DETAIL_NO_WORKFLOW, code=E.STUDY_NO_WORKFLOW)
        workflow_id = study.workflow_id
    # The workflow decides (its validator knows whether a stage failed); the study row may
    # lag the workflow by one activity, so it is not checked here.
    try:
        accepted = await workflows.retry(
            workflow_id, RetryRequest(request_id=request_id(), user_id=str(user.id))
        )
    except WorkflowServiceError as exc:
        raise as_problem(exc) from exc
    logger.info(
        "workflow retry requested",
        extra={"study_id": str(study_id), "workflow_id": workflow_id, "stage": accepted.stage},
    )
    async with session_scope(sessionmaker) as session:
        await StudyEventRepository(session).record(
            study_id,
            "study.retry_requested",
            actor="engineer",
            actor_id=user.id,
            stage=accepted.stage,
            revision=accepted.revision,
            workflow_id=workflow_id,
            detail={"already_requested": accepted.already_requested},
        )
    return RetryRequested(
        workflow_id=workflow_id,
        stage=Stage(accepted.stage),
        revision=accepted.revision,
        already_requested=accepted.already_requested,
    )


@writes.post(
    "/studies/{study_id}/restart",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run a cancelled study again from its uploads (owner only)",
    description="For a study whose execution closed without completing (cancelled, terminated, "
    "timed out, or failed before v0.9): the study goes back to `extracting` on a new revision "
    "(the old revision's rows stay as history; gate drafts for it become stale) and a new "
    "execution of its workflow starts under the same `workflow_id`, reading the intake and the "
    "confirmed documents as they are now. 409 `workflow-running` while the execution runs "
    "(use `.../cancel` first, or `.../retry` for a failed stage), 409 `study-completed` after "
    "it completed, 409 `study-archived`, 404 when the study has no workflow. Repeating after a "
    "503 reuses the reset (docs/api/GATE_DRAFTS_AND_RESUME.md).",
    responses=problems(403, 404),
)
async def restart_study(
    study_id: StudyIdPath,
    request: Request,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    workflows: WorkflowServiceDep,
) -> RestartAccepted:
    settings: Settings = request.app.state.settings
    async with session_scope(sessionmaker) as session:
        study = (await require_study_access(session, user, study_id, RESTART_ROLE)).study
        ensure_not_archived(study)
        if study.workflow_id is None:
            raise NotFound(DETAIL_NO_WORKFLOW, code=E.STUDY_NO_WORKFLOW)
        workflow_id = study.workflow_id
    # The execution's state decides, before anything is written (no transaction open).
    try:
        described = await workflows.describe(workflow_id)
    except WorkflowNotFoundError:
        described = None  # retention took it: the study is restarted from its uploads
    except WorkflowServiceError as exc:
        raise as_problem(exc) from exc
    if described is not None and described.status not in ENDED_UNSUCCESSFULLY:
        raise restart_refused(
            described.status,
            f"Workflow {workflow_id} is {described.status.lower()}; a study is restarted only "
            "after its execution was cancelled, terminated, timed out or failed.",
        )
    async with session_scope(sessionmaker) as session:
        record = await StudyRepository(session).restart(study_id, actor_id=user.id)
        started_input = workflow_input(record.study, settings, requested_by=user.id)
    try:
        ref = await workflows.restart_study(started_input)
    except WorkflowServiceError as exc:
        logger.warning(
            "workflow restart failed",
            extra={"study_id": str(study_id), "exception_type": type(exc).__name__},
        )
        raise as_problem(exc) from exc
    logger.info(
        "workflow restarted",
        extra={
            "study_id": str(study_id),
            "workflow_id": ref.workflow_id,
            "run_id": ref.run_id,
            "revision": record.study.revision,
            "reused_reset": record.reused,
        },
    )
    return RestartAccepted(
        workflow_id=ref.workflow_id,
        run_id=ref.run_id,
        revision=record.study.revision,
        from_stage=record.from_stage,
        from_revision=record.from_revision,
    )
