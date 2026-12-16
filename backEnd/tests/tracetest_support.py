"""Synthetic rows of one study for the trace tests (``basis.audit.study_trace``).

:class:`TraceSeed` builds transient ORM rows (nothing touches a database) with the clock in
the test's hands: ``at(seconds)`` is a moment after :data:`T0`, events take the next ``seq``.
The names, firm and files are invented; no client data.

Rows are written as the code writes them since EVAL_REPORT 166: a run names the request that
started it (``run.started`` ``request_id`` and ``detail.origin``), its steps and calls carry that
request and its user. ``TraceSeed(legacy=True)`` writes them as before (no request on a step,
a call or a run's start), which the trace must still report as missing.

``TraceSeed(starts=True)`` also writes each attempt's ``activity.started`` row, as the worker
has since EVAL_REPORT 167; :meth:`TraceSeed.start` writes one alone (an attempt that never
ended), and :meth:`TraceSeed.work_step` a gather's or capture's step rows.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import insert
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.audit.trace_files import FileRead
from basis.db.enums import Decision, DocumentKind, Stage, StudyStatus
from basis.db.models import (
    ActivityResult,
    Alert,
    ClientError,
    Correction,
    Document,
    GeoGather,
    LlmCall,
    Org,
    PropertyCapture,
    ReportSignature,
    Review,
    Run,
    StepPicture,
    Study,
    StudyEvent,
    User,
)
from basis.db.repositories.study_trace import SeqHoles, TraceRows
from basis.db.session import session_scope
from basis.storage import LocalStorage

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
RESULT_STATUS = {"completed": "completed", "failed": "failed", "cancelled": "running"}
BUCKET = "basis-test"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stored(data: bytes, *, keep: bool = False) -> FileRead:
    """What reading a file with these bytes finds."""
    return FileRead(
        present=True, size=len(data), sha256=sha(data), content=data if keep else None, kept=keep
    )


class TraceSeed:
    def __init__(
        self,
        *,
        status: StudyStatus = StudyStatus.COMPLETED,
        study_id: uuid.UUID | None = None,
        org_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        uid: str = "ada",
        t0: datetime = T0,
        legacy: bool = False,
        starts: bool = False,
    ) -> None:
        """``study_id``, ``org_id``, ``user_id``: rows that already exist in a database (the
        API tests graft the seed onto a study the API created; :func:`persist` then leaves
        those three rows alone)."""
        self.existing = study_id is not None
        #: True: rows as written before EVAL_REPORT 166 (no request on steps, calls, runs).
        self.legacy = legacy
        #: True: each attempt's start row too (EVAL_REPORT 167).
        self.starts = starts
        #: The request each run was started for (``Run.run_id`` to the request id).
        self.run_requests: dict[str, str] = {}
        #: Offset 0. The database tests pass a moment in the real past, so that rows the
        #: API writes during the test come after the seed's.
        self.t0 = t0
        self.org = Org(id=org_id or uuid.uuid4(), name="Acme Engineering")
        self.user = User(
            id=user_id or uuid.uuid4(),
            firebase_uid=uid,
            email=f"{uid}@example.test",
            display_name=uid.title(),
        )
        self.study = Study(
            id=study_id or uuid.uuid4(),
            org_id=self.org.id,
            created_by=self.user.id,
            property_name="Harbor House",
            status=status,
            current_stage=Stage.COMPLETED,
            revision=1,
            workflow_id="study-wf" if uid == "ada" else f"study-wf-{uid}",
            created_at=t0,
        )
        self.users = {self.user.id: self.user}
        self.runs: list[Run] = []
        self.activity_results: list[ActivityResult] = []
        self.events: list[StudyEvent] = []
        self.calls: list[LlmCall] = []
        self.documents: list[Document] = []
        self.reviews: list[Review] = []
        self.corrections: list[Correction] = []
        self.signatures: list[ReportSignature] = []
        self.alerts: list[Alert] = []
        self.client_errors: list[ClientError] = []
        self.gathers: list[GeoGather] = []
        self.captures: list[PropertyCapture] = []
        self.pictures: list[StepPicture] = []
        self._picture_bytes: dict[str, bytes] = {}
        self.seq_holes = SeqHoles()
        self.read_at = t0 + timedelta(hours=1)
        #: False: the events keep the ``seq`` a test gave them (to break the order).
        self.renumber = True
        self._payloads: dict[str, tuple[bytes | None, bytes | None]] = {}

    def at(self, seconds: float) -> datetime:
        return self.t0 + timedelta(seconds=seconds)

    def uri(self, name: str) -> str:
        return f"gs://{BUCKET}/studies/{self.study.id}/{name}"

    # ------------------------------------------------------------------ rows

    def event(self, event_type: str, offset: float, **fields: Any) -> StudyEvent:
        row = StudyEvent(
            id=uuid.uuid4(),
            study_id=self.study.id,
            event_type=event_type,
            actor_type=fields.pop("actor_type", "system"),
            **fields,
        )
        row.seq = 0  # numbered in time order by rows(), as the database would have
        row.created_at = self.at(offset)
        self.events.append(row)
        return row

    def action(self, event_type: str, offset: float, **fields: Any) -> StudyEvent:
        """An engineer's action, with the user and a request id as the API writes them."""
        fields.setdefault("actor_id", self.user.id)
        fields.setdefault("request_id", f"req-{len(self.events) + 1}")
        return self.event(event_type, offset, actor_type="engineer", **fields)

    def run(
        self,
        offset: float = 1,
        *,
        ended: float | None = 900,
        outcome: str | None = "completed",
        events: bool = True,
        version: str = "v1",
        request_id: str = "req-start",
    ) -> Run:
        run = Run(
            id=uuid.uuid4(),
            study_id=self.study.id,
            workflow_id=self.study.workflow_id,
            run_id=f"temporal-{len(self.runs) + 1}",
            workflow_version=version,
            input_revision=1,
            started_at=self.at(offset),
            ended_at=None if ended is None else self.at(ended),
            outcome=None if ended is None else outcome,
            created_at=self.at(offset),
        )
        self.runs.append(run)
        cause: dict[str, Any] = {}
        if not self.legacy:
            self.run_requests[run.run_id] = request_id
            cause = {"request_id": request_id}
        if events:
            self.event(
                "run.started",
                offset,
                workflow_id=run.workflow_id,
                run_id=run.run_id,
                detail=self.origin(),
                **cause,
            )
            if ended is not None:
                self.event(
                    "run.ended",
                    ended,
                    workflow_id=run.workflow_id,
                    run_id=run.run_id,
                    detail={"outcome": outcome, **(self.origin() or {})},
                    **cause,
                )
        return run

    def origin(self) -> dict[str, Any] | None:
        """``detail`` members a run's start and a step's end carry since EVAL_REPORT 166."""
        if self.legacy:
            return None
        return {"origin": "api", "requested_by": str(self.user.id)}

    def stage(self, stage: Stage, offset: float, *, revision: int = 1) -> StudyEvent:
        return self.event("stage.entered", offset, stage=stage, revision=revision)

    def step(
        self,
        run: Run,
        activity_id: str,
        start: float,
        seconds: float,
        *,
        attempt: int = 1,
        outcome: str = "completed",
        code: str | None = None,
        error: str | None = None,
        result: bool = True,
    ) -> StudyEvent:
        """One attempt of a step: its end row as the worker's interceptor writes it, and
        (first attempt) the ``activity_results`` row ``run_once`` claims."""
        detail = {**({"error": error} if error else {}), **(self.origin() or {})}
        if self.starts:
            self.start(run, activity_id, start, attempt=attempt)
        event = self.event(
            f"activity.{outcome}",
            start + seconds,
            workflow_id=run.workflow_id,
            run_id=run.run_id,
            activity=activity_id.split(":", 1)[0],
            activity_id=activity_id,
            attempt=attempt,
            started_at=self.at(start),
            duration_ms=int(seconds * 1000),
            code=code,
            detail=detail or None,
            request_id=self.run_requests.get(run.run_id),
        )
        if result:
            # run_once records a failure, and a cancellation leaves the claim as it was.
            self.result(run, activity_id, start, status=RESULT_STATUS[outcome])
        return event

    def start(self, run: Run, activity_id: str, offset: float, *, attempt: int = 1) -> StudyEvent:
        """An attempt's ``activity.started`` row as the interceptor writes it (EVAL_REPORT 167)."""
        return self.event(
            "activity.started",
            offset,
            workflow_id=run.workflow_id,
            run_id=run.run_id,
            activity=activity_id.split(":", 1)[0],
            activity_id=activity_id,
            attempt=attempt,
            started_at=self.at(offset),
            detail=self.origin(),
            request_id=self.run_requests.get(run.run_id),
        )

    def work_step(
        self,
        row: GeoGather | PropertyCapture,
        name: str,
        start: float,
        seconds: float | None,
        *,
        outcome: str = "ok",
        code: str | None = None,
        attempt: int = 1,
        level: str | None = None,
        parent: str | None = None,
        source: str | None = None,
        started: bool = True,
    ) -> str:
        """One step of a gather or capture (:mod:`basis.worker.work_steps`): its start row,
        and its end row unless ``seconds`` is None (a step that never ended). The step id."""
        prefix, table, key = (
            ("geo", "geo_gather", "gather_id")
            if isinstance(row, GeoGather)
            else ("capture", "property_capture", "capture_id")
        )
        step_id = str(uuid.uuid4())
        detail: dict[str, Any] = {"step": name, "step_id": step_id, key: str(row.id)}
        if parent is not None:
            detail["parent_step_id"] = parent
        if level is not None:
            detail["level"] = level
        if source is not None:
            detail["source"] = source
        columns: dict[str, Any] = {
            "workflow_id": f"{'public-geo' if prefix == 'geo' else 'property-capture'}-{row.id}",
            "run_id": f"{prefix}-run",
            "activity": "gather_public_geo" if prefix == "geo" else "capture_property",
            "activity_id": "1",
            "attempt": attempt,
            "entity_type": table,
            "entity_id": row.id,
            "request_id": "req-work",
        }
        if started:
            self.event(
                f"{prefix}.step_started",
                start,
                started_at=self.at(start),
                detail=dict(detail),
                **columns,
            )
        if seconds is not None:
            self.event(
                f"{prefix}.step_ended",
                start + seconds,
                started_at=self.at(start),
                duration_ms=int(seconds * 1000),
                code=code,
                detail={**detail, "outcome": outcome},
                **columns,
            )
        return step_id

    def result(
        self, run: Run, activity_id: str, offset: float, *, status: str = "running"
    ) -> ActivityResult:
        key = f"{run.workflow_id}:{run.run_id}:{activity_id}"
        for existing in self.activity_results:
            if existing.idempotency_key == key:
                existing.status = status
                return existing
        row = ActivityResult(
            id=uuid.uuid4(),
            run_id=run.id,
            activity=activity_id.split(":", 1)[0],
            idempotency_key=key,
            status=status,
            created_at=self.at(offset),
            updated_at=self.at(offset),
        )
        self.activity_results.append(row)
        return row

    def call(
        self,
        offset: float,
        *,
        run: Run | None,
        activity: str | None,
        attempt: int | None = 1,
        elapsed_ms: int = 2000,
        kind: str = "chat",
        status: str = "ok",
        entity_id: uuid.UUID | None = None,
        cost: str = "0.012500",
        tokens: tuple[int, int] = (1000, 100),
        payloads: tuple[bytes | None, bytes | None] | None = None,
        stage: str | None = "extracting",
        request_id: str | None = None,
        user: bool | None = None,
        logical: uuid.UUID | None = None,
        call_attempt: int | None = 1,
        followed_by: str | None = None,
        error_kind: str | None = None,
        http_status: int | None = None,
    ) -> LlmCall:
        """A paid call whose ledger row is written at ``offset`` (when the call returned).
        ``payloads``: the stored request and response bytes (None: the default ones; a None
        member: that one was never stored). ``request_id``: the API request that caused it
        (default: its run's; none for a call with no run); ``user``: whether it names the
        seed's user (default: when it has a request). A legacy seed names neither.
        ``logical``, ``call_attempt``, ``followed_by``: which attempt of which call the row is
        (EVAL_REPORT 168; a new call of its own, attempt 1, by default for a chat call);
        ``call_attempt=None`` or a legacy seed: a row recorded as the whole call, as before.
        A failed attempt with no tokens is developer-only at cost 0."""
        call_id = uuid.uuid4()
        attempt_row = kind == "chat" and call_attempt is not None and not self.legacy
        developer_only = status != "ok" and tokens == (0, 0)
        if request_id is None and run is not None and not self.legacy:
            request_id = self.run_requests.get(run.run_id)
        names_user = (request_id is not None) if user is None else user
        request, response = payloads or (
            json.dumps({"messages": [{"role": "user", "content": "count the doors"}]}).encode(),
            json.dumps({"output": "3 doors"}).encode(),
        )
        row = LlmCall(
            id=call_id,
            study_id=self.study.id,
            run_id=None if run is None else run.id,
            activity=activity,
            provider="openai",
            model="gpt-test-2026",
            requested_model="gpt-test",
            prompt_name="photo_countables",
            prompt_version="photo_countables/v3",
            input_tokens=tokens[0] if kind == "chat" else 0,
            output_tokens=tokens[1] if kind == "chat" else 0,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
            reasoning_output_tokens=0,
            cost_usd=Decimal(0) if status != "ok" and tokens == (0, 0) else Decimal(cost),
            latency_ms=elapsed_ms,
            elapsed_ms=elapsed_ms,
            kind=kind,
            status=status,
            error=None if status == "ok" else "ProviderUnavailable: 503",
            stage=stage,
            revision=1,
            activity_attempt=attempt,
            entity_type=None if entity_id is None else "photo",
            entity_id=entity_id,
            finish_reason="stop",
            request_uri=None if request is None else self.uri(f"llm/{call_id}.request.json"),
            request_sha256=None if request is None else sha(request),
            response_uri=None if response is None else self.uri(f"llm/{call_id}.response.json"),
            response_sha256=None if response is None else sha(response),
            api_request_id=request_id,
            user_id=self.user.id if names_user else None,
            logical_call_id=(logical or uuid.uuid4()) if attempt_row else None,
            call_attempt=call_attempt if attempt_row else None,
            followed_by=followed_by if attempt_row else None,
            error_kind=error_kind if status != "ok" else None,
            http_status=http_status,
            developer_only=developer_only,
        )
        row.created_at = self.at(offset)
        self.calls.append(row)
        self._payloads[str(call_id)] = (request, response)
        return row

    def document(
        self, offset: float, *, event: bool = True, confirmed: bool = True, data: bytes = b"JPEG"
    ) -> Document:
        row = Document(
            id=uuid.uuid4(),
            study_id=self.study.id,
            kind=DocumentKind.PHOTO,
            filename="kitchen 01.jpg",
            content_type="image/jpeg",
            bytes=len(data),
            sha256=sha(data),
            uploaded_by=self.user.id,
            uploaded_at=self.at(offset) if confirmed else None,
            created_at=self.at(offset - 1),
        )
        row.gcs_uri = self.uri(f"{row.id}/kitchen 01.jpg")
        self.documents.append(row)
        if event and confirmed:
            self.action(
                "document.uploaded",
                offset,
                entity_type="document",
                entity_id=row.id,
                detail={"filename": row.filename, "kind": "photo", "bytes": row.bytes},
            )
        return row

    def review(self, offset: float, *, event: bool = True, corrections: int = 0) -> Review:
        row = Review(
            id=uuid.uuid4(),
            study_id=self.study.id,
            stage=Stage.APPRAISAL_REVIEW,
            revision=1,
            decision=Decision.APPROVE,
            reviewer_id=self.user.id,
            idempotency_key=str(uuid.uuid4()),
            created_at=self.at(offset),
        )
        self.reviews.append(row)
        if event:
            self.action(
                "review.decided",
                offset,
                stage=Stage.APPRAISAL_REVIEW,
                revision=1,
                entity_type="review",
                entity_id=row.id,
                detail={"decision": "approve", "corrections": corrections},
            )
        for _ in range(corrections):
            self.correction(offset, review=row)
        return row

    def correction(
        self, offset: float, *, review: Review | None = None, event: bool = True
    ) -> Correction:
        row = Correction(
            id=uuid.uuid4(),
            study_id=self.study.id,
            entity_type="room",
            entity_id=uuid.uuid4(),
            revision=1,
            before={"name": "Kitchn"},
            after={"name": "Kitchen"},
            reason="spelling",
            reviewer_id=self.user.id,
            created_at=self.at(offset),
        )
        self.corrections.append(row)
        if event:
            self.action(
                "correction.recorded",
                offset,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                before=row.before,
                after=row.after,
                detail={
                    "correction_id": str(row.id),
                    "review_id": None if review is None else str(review.id),
                    "reason": row.reason,
                },
            )
        return row

    def export(self, offset: float, data: bytes = b'{"format": 1}') -> tuple[StudyEvent, str]:
        uri = self.uri("exports/rev-1.json")
        event = self.event(
            "export.written",
            offset,
            stage=Stage.EXPORTING,
            revision=1,
            detail={
                "uri": uri,
                "sha256": sha(data),
                "assets_csv": self.uri("exports/rev-1.assets.csv"),
                "report": {
                    "files": {
                        "report.pdf": {
                            "uri": self.uri("exports/rev-1.report.pdf"),
                            "sha256": sha(b"%PDF report"),
                        }
                    },
                    "draft": False,
                },
            },
        )
        return event, uri

    def signature(
        self, offset: float, *, event: bool = True, data: bytes = b"%PDF signed"
    ) -> ReportSignature:
        row = ReportSignature(
            id=uuid.uuid4(),
            study_id=self.study.id,
            revision=1,
            signed_by=self.user.id,
            signed_at=self.at(offset),
            engineer={"name": "Ada Lovelace", "credentials": "PE"},
            statement_version=1,
            export_sha256=sha(b"export"),
            reviewed_sha256=sha(b"reviewed"),
            pdf_uri=self.uri("exports/rev-1.report.signed.pdf"),
            pdf_sha256=sha(data),
            created_at=self.at(offset),
        )
        self.signatures.append(row)
        if event:
            self.action(
                "report.signed",
                offset,
                revision=1,
                entity_type="signature",
                entity_id=row.id,
                detail={"pdf_uri": row.pdf_uri, "pdf_sha256": row.pdf_sha256},
            )
        return row

    def gather(
        self,
        offset: float,
        *,
        status: str = "succeeded",
        seconds: float = 20,
        events: bool = True,
        sources: list[dict[str, Any]] | None = None,
        code: str | None = None,
    ) -> GeoGather:
        done = status in ("succeeded", "failed")
        row = GeoGather(
            id=uuid.uuid4(),
            study_id=self.study.id,
            requested_by=self.user.id,
            status=status,
            pin_version=1,
            lat=41.0,
            lon=-93.0,
            code=code,
            reason="the parcel layer did not answer" if status == "failed" else None,
            sources=sources
            if sources is not None
            else [{"source": "us-naip", "kind": "imagery", "status": "ok", "seconds": 3.2}],
            started_at=None if status == "queued" else self.at(offset + 1),
            finished_at=self.at(offset + 1 + seconds) if done else None,
            created_at=self.at(offset),
            updated_at=self.at(offset),
        )
        self.gathers.append(row)
        if events:
            self.action("geo.requested", offset, entity_type="geo_gather", entity_id=row.id)
            if status != "queued":
                self.event("geo.started", offset + 1, entity_type="geo_gather", entity_id=row.id)
            if done:
                self.event(
                    "geo.completed" if status == "succeeded" else "geo.failed",
                    offset + 1 + seconds,
                    entity_type="geo_gather",
                    entity_id=row.id,
                    code=code,
                    detail={"gather_id": str(row.id)},
                )
        return row

    def capture(
        self,
        offset: float,
        *,
        status: str = "succeeded",
        seconds: float = 30,
        code: str | None = None,
    ) -> PropertyCapture:
        done = status in ("succeeded", "failed")
        row = PropertyCapture(
            id=uuid.uuid4(),
            study_id=self.study.id,
            requested_by=self.user.id,
            status=status,
            pin_version=1,
            code=code,
            reason="the pictures could not be taken" if status == "failed" else None,
            started_at=None if status == "queued" else self.at(offset + 1),
            finished_at=self.at(offset + 1 + seconds) if done else None,
            views=4 if status == "succeeded" else 0,
            notes=[],
            created_at=self.at(offset),
            updated_at=self.at(offset),
        )
        self.captures.append(row)
        self.action("capture.requested", offset, entity_type="capture", entity_id=row.id)
        if status != "queued":
            self.event("capture.started", offset + 1, entity_type="capture", entity_id=row.id)
        if done:
            self.event(
                "capture.completed" if status == "succeeded" else "capture.failed",
                offset + 1 + seconds,
                entity_type="capture",
                entity_id=row.id,
                code=code,
                detail={"capture_id": str(row.id)},
            )
        return row

    def picture(
        self,
        offset: float,
        *,
        source: str = "lidar",
        work_id: uuid.UUID | None = None,
        step: str = "all dots",
        label: str = "03-all-dots",
        position: int | None = 3,
        missing_code: str | None = None,
        data: bytes = b"\xff\xd8 a step picture",
    ) -> StepPicture:
        """A ``step_pictures`` row (EVAL_REPORT 170): saved with ``data`` as its file, or
        missing with ``missing_code``."""
        saved = missing_code is None
        uri = self.uri(f"pictures/{source}/{label}.jpg") if saved else None
        row = StepPicture(
            id=uuid.uuid4(),
            study_id=self.study.id,
            source=source,
            work_id=work_id,
            step=step,
            label=label,
            position=position,
            revision=None,
            status="saved" if saved else "missing",
            uri=uri,
            sha256=sha(data) if saved else None,
            bytes=len(data) if saved else None,
            content_type="image/jpeg" if saved else None,
            width=800 if saved else None,
            height=800 if saved else None,
            code=missing_code,
            detail={"what": step} if saved else {"why": "the aerial was not there"},
            created_at=self.at(offset),
        )
        self.pictures.append(row)
        if uri is not None:
            self._picture_bytes[uri] = data
        return row

    # ------------------------------------------------------------------ the whole

    def file_bytes(self) -> dict[str, bytes]:
        """Every stored file the rows name, with the bytes they were hashed from."""
        found: dict[str, bytes] = {}
        for call in self.calls:
            request, response = self._payloads[str(call.id)]
            if call.request_uri and request is not None:
                found[call.request_uri] = request
            if call.response_uri and response is not None:
                found[call.response_uri] = response
        for document in self.documents:
            if document.uploaded_at is not None:
                found[document.gcs_uri] = b"JPEG"
        for signature in self.signatures:
            found[signature.pdf_uri] = b"%PDF signed"
        for event in self.events:
            if event.event_type == "export.written":
                detail = event.detail
                found[detail["uri"]] = b'{"format": 1}'
                found[detail["assets_csv"]] = b"label,cost\n"
                found[detail["report"]["files"]["report.pdf"]["uri"]] = b"%PDF report"
        found.update(self._picture_bytes)
        return found

    def files(self, *, keep: bool = False) -> dict[str, FileRead]:
        """What reading every stored file finds when storage holds exactly what was written."""
        payloads = {
            uri
            for call in self.calls
            for uri in (call.request_uri, call.response_uri)
            if uri is not None
        }
        return {
            uri: stored(data, keep=keep and uri in payloads)
            for uri, data in self.file_bytes().items()
        }

    def rows(self) -> TraceRows:
        if self.renumber:
            ordered = sorted(enumerate(self.events), key=lambda pair: (pair[1].created_at, pair[0]))
            for seq, (_, event) in enumerate(ordered, start=101):
                event.seq = seq
        return TraceRows(
            study=self.study,
            org=self.org,
            users=self.users,
            runs=self.runs,
            activity_results=self.activity_results,
            events=sorted(self.events, key=lambda e: e.seq),
            calls=sorted(self.calls, key=lambda c: (c.created_at, str(c.id))),
            documents=self.documents,
            reviews=self.reviews,
            corrections=self.corrections,
            signatures=self.signatures,
            alerts=self.alerts,
            client_errors=self.client_errors,
            gathers=self.gathers,
            captures=self.captures,
            pictures=self.pictures,
            seq_holes=self.seq_holes,
            read_at=self.read_at,
        )


def clean_study(uid: str = "ada", *, t0: datetime = T0, starts: bool = False) -> TraceSeed:
    """A small study in which nothing is wrong and nothing is missing: created, one photo,
    extraction with one step and one call, a review, an export, a signature. ``starts``: each
    attempt's start row too (EVAL_REPORT 167)."""
    seed = TraceSeed(uid=uid, t0=t0, starts=starts)
    seed.action("study.created", 0)
    photo = seed.document(0.5)
    seed.action("study.started", 0.8, request_id="req-start")
    run = seed.run(1, ended=200)
    seed.stage(Stage.EXTRACTING, 2)
    seed.step(run, f"analyze_photo:{photo.id}:r1", 3, 10)
    seed.call(9, run=run, activity="analyze_photo", entity_id=photo.id)
    seed.stage(Stage.APPRAISAL_REVIEW, 20)
    seed.event("gate.opened", 21, stage=Stage.APPRAISAL_REVIEW, revision=1)
    seed.review(60)
    seed.stage(Stage.EXPORTING, 61)
    seed.step(run, "export_report:r1", 62, 4)
    seed.export(65)
    seed.stage(Stage.COMPLETED, 70)
    seed.signature(120)
    return seed


def finding(document: dict[str, Any], group: str, code: str) -> dict[str, Any] | None:
    for item in document[group]:
        if item["code"] == code:
            return dict(item)
    return None


def entry_named(document: dict[str, Any], name: str) -> dict[str, Any]:
    found = [e for e in document["entries"] if e["name"] == name]
    assert len(found) == 1, (name, len(found))
    return dict(found[0])


# --------------------------------------------------------------------------- a database


async def insert_row(session: AsyncSession, row: Any) -> None:
    """One transient row as a plain INSERT of the values it carries (``seq`` is the
    database's: an identity column that is always generated)."""
    mapper = sa_inspect(type(row))
    values = {}
    for attribute in mapper.column_attrs:
        value = getattr(row, attribute.key)
        if value is not None and attribute.key != "seq":
            values[attribute.columns[0].name] = value
    await session.execute(insert(mapper.local_table).values(values))


async def persist(
    sessionmaker: async_sessionmaker[AsyncSession],
    seed: TraceSeed,
    *,
    storage: LocalStorage | None = None,
) -> None:
    """Write the seed's rows to PostgreSQL (events in time order, so ``seq`` and the
    recorded time agree as they do in a real study) and, with ``storage``, every stored
    file the rows name with the bytes they were hashed from. Alerts and browser error
    records are left out (they hang off the outbox and the issues table)."""
    seed.rows()
    async with session_scope(sessionmaker) as session:
        head = [] if seed.existing else [seed.org, seed.user, seed.study]
        events = sorted(seed.events, key=lambda event: event.seq)
        for row in (
            *head,
            *seed.runs,
            *seed.activity_results,
            *seed.documents,
            *seed.reviews,
            *seed.corrections,
            *seed.signatures,
            *seed.gathers,
            *seed.captures,
            *events,
            *seed.calls,
            *seed.pictures,
        ):
            await insert_row(session, row)
    if storage is not None:
        for uri, data in seed.file_bytes().items():
            path = storage.path_for(uri)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
