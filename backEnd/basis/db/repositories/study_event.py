"""The per-study timeline (``study_events``): what happened to a study, in order.

Append-only (``forbid_mutation()``), one row per occurrence, written in the same transaction
as the change it records where there is one (a decision, a stage move, a correction applied
to a row), so a rollback removes both; the worker's activity timings are written by the
activity interceptor (``basis.worker.interceptors``) in their own short transaction, since an
activity's own transaction may never commit. The route ``GET /v1/studies/{id}/timeline`` and
the export's ``summary.timeline`` read it by study; ``GET /v1/me/activity`` reads one user's
own rows across their studies (:meth:`StudyEventRepository.list_for_actor`)
(docs/api/TIMELINE_AND_AUDIT.md). Some rows are for Basis developers only
(:data:`OPERATOR_ONLY_EVENTS`): none of these reads returns them; the developers' study trace
reads them.

Event vocabulary (``event_type``; the actor in brackets):

* ``study.created`` [engineer], ``study.intake_set`` [engineer] (``detail``: the intake's
  ``version_before``/``version_after`` and ``if_match``), ``study.archived`` [engineer],
  ``study.unarchived`` [engineer] (``after.status`` the status it came back to);
* ``document.uploaded`` [engineer]: an upload confirmed (``entity_id`` the document);
* ``study.started`` [engineer]: ``POST .../start`` moved the study to ``extracting``;
* ``run.started`` / ``run.ended`` [system]: the Temporal execution (``detail.outcome``);
* ``stage.entered`` [engineer or system]: the study row moved to ``stage``/``revision``
  (``before.stage``/``before.revision`` where it came from; the engineer's decision moves it
  first, the workflow's ``transition`` converges);
* ``gate.opened`` [system]: the workflow opened a review gate (the study is
  ``waiting_review`` at ``stage``);
* ``activity.started`` [system; developers only, :data:`OPERATOR_ONLY_EVENTS`]: one attempt of an
  activity began, written by the worker's interceptor before the attempt runs (``started_at``,
  ``attempt``, the Temporal ids and ``detail.origin``; no ``duration_ms``); an attempt with this row
  and no end row started and never ended (EVAL_REPORT 167);
* ``activity.completed`` / ``activity.failed`` / ``activity.cancelled`` [system]: one
  attempt of an activity ended; ``started_at``, ``duration_ms``, ``attempt``, ``code`` and
  ``detail.error`` on a failure;
* ``review.decided`` [engineer]: a decision (``entity_id`` the review; ``detail``:
  decision, corrections, comment);
* ``correction.recorded`` [engineer]: one correction the decision carried (``entity_type``,
  ``entity_id`` the corrected row of the decided revision, ``before``/``after``, ``detail.
  correction_id``);
* ``entity.corrected`` / ``entity.added`` / ``entity.moved`` / ``entity.merged``
  [engineer]: the row of the next revision that an applied correction produced
  (``entity_id`` the new row, ``detail.carried_from`` the old one, ``detail.correction_id``);
* ``entity.removed`` [engineer]: a component row an applied ``component_remove`` left out of
  the next revision (``entity_id`` the removed row, which has no successor; ``before`` its
  values; ``detail.kind``); ``entity.added`` also for an appraisal field an
  ``extraction_field_add`` added (``entity_id`` the new field row);
* ``entity.deleted`` [engineer]: a manual photo object soft-deleted; ``entity.added``
  also for a manual photo object;
* ``revision.carried`` [system]: ``apply_corrections`` copied the rest of a revision
  (``detail`` counts per table);
* ``corrections.refused`` [system]: ``apply_corrections`` refused a rejection's corrections
  (``code``); the revision started without them;
* ``inventory.rebuilt`` [model]: ``reconcile_rooms`` replaced a room's inventory rows
  (``entity_id`` the room, ``detail.deleted``/``written``);
* ``room.voted`` [model]: ``reconcile_rooms``' vote changed a file-name room's type or
  floor (``entity_id`` the room, ``before``/``after``, ``detail.sources`` per field);
* ``stage.failed`` / ``stage.failure_cleared`` [system]: ``record_failure`` (``code``);
* ``study.stalled`` / ``review.reminded`` [system]; ``study.retry_requested`` /
  ``study.cancel_requested`` [engineer];
* ``study.restarted`` [engineer]: ``POST .../restart`` reset a study whose execution had
  closed without completing (cancelled, terminated, timed out, failed before v0.9) to
  ``extracting`` at a new revision for a new execution (``before`` the stage, revision and
  status it left, ``after`` the new ones, ``detail.workflow_id``); a ``stage.entered`` row
  goes with it. Gate drafts (``review_drafts``) record no event: a draft is work in progress
  that changes nothing about the study and is saved on every edit; its corrections enter the
  trail as ``correction.recorded`` when the decision is submitted, and ``review.decided``
  records ``draft_discarded`` (docs/api/GATE_DRAFTS_AND_RESUME.md);
* ``study.reopened`` / ``revision.restored`` [engineer] (docs/api/REVISIONS.md): a completed
  study moved to a review gate on a new revision for a resumed execution (``before`` the
  stage and revision it left, ``after`` the gate and the new revision; ``detail``:
  ``from_revision`` the revision copied, ``reason``, the recompute plan, ``workflow_id``); a
  ``stage.entered`` row goes with it, and ``revision.carried`` (``detail.through``,
  ``detail.reason``, the row counts) when the workflow has copied the rows;
* ``export.written`` [system]: the export (``detail.uri``, ``detail.sha256``);
* ``study.purged`` [system]: the retention purge deleted the study's uploaded files from
  storage, keeping the exports and every row (``detail``: ``retention_days``, ``rule_from``,
  ``objects_deleted``, ``objects_kept``, ``missing``; docs/api/RETENTION_AND_ALERTS.md);
* ``study.report_answers_set`` [engineer]: the study's report answers (``before``/``after``;
  ``detail``: ``version_before``/``version_after``, ``if_match``);
* ``report.signed`` [engineer]: the engineer signed the revision's report (``entity_id`` the
  signature; ``detail``: the attested engineer, the certification version, the sha256 of the
  export, the reviewed preview and the signed PDF, its uri);
* ``client.error`` [engineer]: the web app reported an error this user hit in the browser
  while on this study (docs/api/CLIENT_ERRORS.md): ``entity_id`` the ``client_errors`` record
  (the whole event), ``code`` the failed request's catalogue code, ``request_id`` the report's
  own request, ``detail`` the kind, type, message, screen, route, the failed request's method,
  route, status and request id, the build and the client's event id; written only when the
  reporter can see the study;
* ``convention.promoted`` [engineer]: ``promote_conventions`` promoted an approved asset's
  ruling to the firm's conventions (``entity_id`` the asset; ``detail`` key, bucket,
  ``agrees_with_rules``, outcome, approvals); ``convention.replaced`` [engineer]: the
  approved answer replaced a different convention (``code``
  ``E.ASSETS_CONVENTION_REPLACED``, ``before`` the replaced row);
* ``operator.document_accessed`` [operator]: a Basis platform operator opened one of the
  study's uploaded files for support (``GET /v1/ops/studies/{id}/documents/{id}/content``,
  docs/api/OPS_DOCUMENTS.md): ``actor_id`` the operator's ``users`` row, ``entity_id`` the
  document, ``detail`` the reason, ``client_error_id``, the file's name, kind, sha256 and
  size; recorded before the bytes are read (migration ``0030``).
* ``operator.trace_accessed`` [operator]: a Basis platform operator opened the study's whole
  trace (``GET /v1/ops/studies/{id}/trace``, docs/api/STUDY_TRACE.md), which shows the
  study's prompts, answers and file references: ``actor_id`` the operator's ``users`` row,
  ``entity_type`` ``study``, ``detail`` the reason and what was asked for (``verify``,
  ``payloads``, ``format``, ``limit``, ``cursor``); recorded before anything is read.
* ``property.pin_set`` [engineer]: ``PUT .../property/pin`` (``before``/``after`` the pin,
  ``detail`` the versions); ``property.pin_placed`` [system]: the capture's search put the
  found point on a pin that had only an address (docs/api/PROPERTY_CAPTURE.md);
* ``property.street_view_saved`` / ``property.street_view_removed`` [engineer]: a street-level
  view saved or removed, on the Property page or for an outside row at the assets review
  (``entity_id`` the view, ``after``/``before`` its panorama id, direction, zoom, note and the
  row's component ``label`` or null; migrations ``0041`` and ``0042``, EVAL_REPORT 126, 127);
* ``capture.requested`` [engineer], ``capture.started`` / ``capture.completed`` [system]: a capture
  of the property (``entity_id`` the capture; ``code`` ``E.CAPTURE_COMPLETED`` on completion);
  ``capture.paused`` / ``capture.failed`` [system]: ``code`` the ``BASIS-CAPTURE-<nnn>``, ``detail``
  the engineer's sentence (``reason``), ``resume_at``, the signal, its HTTP status and the evidence
  prefix (migration ``0036``); ``capture.part_failed`` [system]: a part of the capture did not work
  while it went on (history, street level, an unread date; ``code`` 018 to 021, ``detail`` the
  engineer's sentence, ``part`` and the evidence; EVAL_REPORT 99); ``capture.step_started`` /
  ``capture.step_ended`` [system; developers only]: one step of the capture (the worker's attempt,
  ``locate``, ``pin check``, each ``view``, the ``history``, ``street`` and ``terrain`` parts) began
  or ended, as a gather's steps below;
* ``geo.requested`` [engineer, or system beside a capture]: a gather of the public records queued
  (``entity_id`` the gather, ``detail.pin_version``); ``geo.started`` [system]: the geo worker began
  it; ``geo.completed`` [system]: it finished (``code`` ``E.GEO_COMPLETED``; ``detail``:
  ``gather_id``, ``views``, ``failed`` the count of sources that failed, and ``lidar``, which lidar
  the gather used or why none: ``outcome`` ``used`` / ``none`` / ``failed`` / ``off``, ``source``,
  ``project``, ``year``, ``code``, ``shell`` ``drafted`` / ``refused`` / ``unread`` / ``off``,
  ``shell_code``, ``footprint_on_record``, and ``settings`` only where no lidar record was stored to
  carry them; :func:`basis.geo.trace.lidar_trace`, EVAL_REPORT 161); ``geo.source_failed`` [system]:
  one public source failed and the others went on (``code`` the ``BASIS-GEO-<nnn>``; ``detail``:
  ``source``, ``kind``, ``status``, ``detail``, ``seconds``; ``status`` ``throttled`` is the lidar
  tile server refusing a further connection while the tiles were read all the same, EVAL_REPORT 163,
  with ``refusals`` the count, EVAL_REPORT 165); ``geo.site_area_checked`` [system]: the parcel
  checked against the appraisal's site area (``code`` a flag or an adjacent-parcels match, none when
  they agree; ``detail`` the check); ``geo.failed`` [system]: the gather failed (``code``,
  ``detail.reason``) (migration ``0038``, docs/api/PUBLIC_GEO.md); ``geo.step_started`` /
  ``geo.step_ended`` [system; developers only]: one step of the gather (the worker's attempt,
  ``detail.level`` ``attempt``; each source read: ``parcels``, ``imagery year``, ``imagery``,
  ``lidar`` and each ``lidar source``, ``structure``, ``lidar shell``, ``site check``) began or
  ended: ``entity_id`` the gather, the attempt's Temporal ids, ``started_at``; on the end
  ``duration_ms`` and ``code``; ``detail``: ``step``, ``step_id`` (shared by the two rows),
  ``parent_step_id``, ``source``, ``view``, ``year``, ``gather_id``, and on the end ``outcome``
  (``ok``, ``none``, ``blank``, ``failed``, ``error``, ``cancelled``, ``paused``) and ``error``
  (:mod:`basis.worker.work_steps`, EVAL_REPORT 167).

Durations: an ``activity.*`` end row carries ``started_at`` (the attempt's start on the
worker's clock) and ``duration_ms`` (monotonic on the worker), so a step's duration never
depends on two clocks; the stage durations come from consecutive ``stage.entered`` rows.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.db.enums import Stage
from basis.db.models import OrgMember, Study, StudyEvent
from basis.obs.logging import get_context

Actor = Literal["engineer", "model", "system", "operator"]

MAX_TIMELINE_PAGE: Final = 1000
MAX_ERROR_CHARS: Final = 2000


def request_id() -> str | None:
    """The API request in the log context: bound by the API's middleware for a request, and in
    the worker from the activity's origin header (``basis.workflow.origin``, EVAL_REPORT 166)."""
    value = get_context().get("request_id")
    return value if isinstance(value, str) else None


def context_user_id() -> uuid.UUID | None:
    """The signed-in user in the log context (the API binds it on sign-in; the worker binds the
    user of the request an activity's origin names), else None."""
    value = get_context().get("user_id")
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def origin_detail() -> dict[str, Any]:
    """What started or moved a workflow execution, from the activity's log context, for the
    ``run.started`` and ``run.ended`` details: ``origin`` (``api`` or ``system``) and, for a
    request, ``requested_by``; empty when the activity carries no origin (an execution recorded
    before patch ``request-origin-v1``)."""
    context = get_context()
    kind = context.get("origin")
    if kind not in ("api", "system"):
        return {}
    detail: dict[str, Any] = {"origin": kind}
    user = context.get("user_id")
    if kind == "api" and isinstance(user, str):
        detail["requested_by"] = user
    return detail


@dataclass(frozen=True, slots=True)
class EventPage:
    items: list[StudyEvent]
    next_seq: int | None


@dataclass(frozen=True, slots=True)
class ActorEvent:
    """One of a user's own events with the study it belongs to."""

    event: StudyEvent
    study_id: uuid.UUID
    property_name: str


@dataclass(frozen=True, slots=True)
class ActorEventPage:
    items: list[ActorEvent]
    next_seq: int | None


MAX_ACTIVITY_PAGE: Final = 200

#: Rows for Basis developers only (EVAL_REPORT 167): every attempt's start, and a public-records
#: gather's and a property capture's own steps. They are read by the developers' study trace
#: (``GET /v1/ops/studies/{id}/trace`` and ``python -m basis.audit.study_trace``, through
#: :class:`~basis.db.repositories.study_trace.StudyTraceRepository`), never by a firm: every
#: read on this repository leaves them out, so the timeline, its steps, the audit, a user's
#: activity and the export's ``summary.timeline`` are what they were before the rows existed.
#: A new reader of ``study_events`` outside this repository is refused by
#: ``tests/unit/db/test_operator_only_events.py`` until it says how it treats them.
OPERATOR_ONLY_EVENTS: Final = frozenset(
    {
        "activity.started",
        "geo.step_started",
        "geo.step_ended",
        "capture.step_started",
        "capture.step_ended",
    }
)


class StudyEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        study_id: uuid.UUID,
        event_type: str,
        *,
        actor: Actor,
        actor_id: uuid.UUID | None = None,
        stage: Stage | str | None = None,
        revision: int | None = None,
        workflow_id: str | None = None,
        run_id: str | None = None,
        activity: str | None = None,
        activity_id: str | None = None,
        attempt: int | None = None,
        started_at: datetime | None = None,
        duration_ms: int | None = None,
        entity_type: str | None = None,
        entity_id: uuid.UUID | None = None,
        code: str | None = None,
        before: Any | None = None,
        after: Any | None = None,
        detail: dict[str, Any] | None = None,
    ) -> StudyEvent:
        """Append one event (flushed, not committed: the caller's transaction decides)."""
        row = StudyEvent(
            study_id=study_id,
            event_type=event_type,
            stage=Stage(stage) if isinstance(stage, str) else stage,
            revision=revision,
            actor_type=actor,
            actor_id=actor_id,
            workflow_id=workflow_id,
            run_id=run_id,
            activity=activity,
            activity_id=activity_id,
            attempt=attempt,
            started_at=started_at,
            duration_ms=duration_ms,
            entity_type=entity_type,
            entity_id=entity_id,
            code=code,
            request_id=request_id(),
            before=before,
            after=after,
            detail=detail,
        )
        self._session.add(row)
        await self._session.flush()
        return row

    async def list_for_study(
        self,
        study_id: uuid.UUID,
        *,
        after_seq: int | None = None,
        limit: int | None = None,
        event_types: Sequence[str] | None = None,
    ) -> EventPage:
        """The study's events in ``seq`` order, optionally after ``after_seq`` (keyset) and
        limited; ``next_seq`` is the cursor for the next page (None on the last). Never the
        developer-only rows (:data:`OPERATOR_ONLY_EVENTS`), whatever ``event_types`` names."""
        stmt = select(StudyEvent).where(
            StudyEvent.study_id == study_id,
            StudyEvent.event_type.not_in(OPERATOR_ONLY_EVENTS),
        )
        if after_seq is not None:
            stmt = stmt.where(StudyEvent.seq > after_seq)
        if event_types:
            stmt = stmt.where(StudyEvent.event_type.in_(list(event_types)))
        stmt = stmt.order_by(StudyEvent.seq)
        if limit is None:
            rows = list((await self._session.scalars(stmt)).all())
            return EventPage(items=rows, next_seq=None)
        rows = list((await self._session.scalars(stmt.limit(limit + 1))).all())
        items = rows[:limit]
        return EventPage(items=items, next_seq=items[-1].seq if len(rows) > limit else None)

    async def list_for_actor(
        self,
        user_id: uuid.UUID,
        *,
        before_seq: int | None = None,
        limit: int = 50,
        event_types: Sequence[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> ActorEventPage:
        """The user's own events (``actor_id``) across every study they can see now (a
        member of the study's firm), newest first (``seq`` descending), optionally below
        ``before_seq`` (keyset), between ``since`` and ``until`` (inclusive, on
        ``created_at``) and of ``event_types``; each with the study's id and property name.
        ``next_seq`` is the cursor for the next page (None on the last). Served by
        ``ix_study_events_actor_id_seq`` (migration ``0022``). Never the developer-only rows
        (:data:`OPERATOR_ONLY_EVENTS`)."""
        if not 1 <= limit <= MAX_ACTIVITY_PAGE:
            raise ValueError(f"limit must be between 1 and {MAX_ACTIVITY_PAGE}")
        stmt = (
            select(StudyEvent, Study.id, Study.property_name)
            .join(Study, Study.id == StudyEvent.study_id)
            .join(
                OrgMember,
                and_(OrgMember.org_id == Study.org_id, OrgMember.user_id == user_id),
            )
            .where(
                StudyEvent.actor_id == user_id,
                StudyEvent.event_type.not_in(OPERATOR_ONLY_EVENTS),
            )
        )
        if before_seq is not None:
            stmt = stmt.where(StudyEvent.seq < before_seq)
        if event_types:
            stmt = stmt.where(StudyEvent.event_type.in_(list(event_types)))
        if since is not None:
            stmt = stmt.where(StudyEvent.created_at >= since)
        if until is not None:
            stmt = stmt.where(StudyEvent.created_at <= until)
        stmt = stmt.order_by(StudyEvent.seq.desc()).limit(limit + 1)
        rows = [
            ActorEvent(event=event, study_id=study_id, property_name=name)
            for event, study_id, name in (await self._session.execute(stmt)).all()
        ]
        items = rows[:limit]
        return ActorEventPage(
            items=items, next_seq=items[-1].event.seq if len(rows) > limit else None
        )

    async def for_entities(
        self, study_id: uuid.UUID, entity_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[StudyEvent]]:
        """The entity events (``entity.*``) of each id, in order."""
        if not entity_ids:
            return {}
        stmt = (
            select(StudyEvent)
            .where(
                StudyEvent.study_id == study_id,
                StudyEvent.entity_id.in_(list(entity_ids)),
                StudyEvent.event_type.startswith("entity."),
            )
            .order_by(StudyEvent.seq)
        )
        found: dict[uuid.UUID, list[StudyEvent]] = {}
        for row in (await self._session.scalars(stmt)).all():
            assert row.entity_id is not None
            found.setdefault(row.entity_id, []).append(row)
        return found
