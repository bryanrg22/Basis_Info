"""Every row one study's trace is built from (:mod:`basis.audit.study_trace`,
docs/api/STUDY_TRACE.md, EVAL_REPORT 164).

Read-only: :meth:`StudyTraceRepository.load` selects the study, its firm, its runs and their
``activity_results``, every ``study_events`` and ``llm_calls`` row, its documents, reviews,
corrections, signatures, alerts, browser error records, gathers, captures and step pictures, and
the users those rows name (for their display), in seventeen queries whatever the study's size.
It also counts the ``seq`` values between the study's first and last event that belong to no row of
any study (a hole: a write that rolled back, or a deleted row).
:meth:`StudyTraceRepository.refresh` reads again for ``--follow``: only the events after the
last ``seq`` and the calls after the last one, and the small tables whole.

Nothing here writes. :func:`read_only` opens a transaction PostgreSQL itself refuses writes in
(``SET TRANSACTION READ ONLY``), which the command uses for every read it makes.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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

#: At most this many missing ``seq`` values are listed one by one; the count is always whole.
MAX_HOLES_LISTED: Final = 200


@dataclass(frozen=True, slots=True)
class SeqHoles:
    """The ``study_events.seq`` values between the study's first and last event that no row
    of any study holds: ``count`` of them, the first ``MAX_HOLES_LISTED`` in ``values``."""

    count: int = 0
    values: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class LateRow:
    """A row a re-read found below what had already been read (EVAL_REPORT 167): it committed
    after a row with a higher ``seq`` (or a later ``created_at``, for a call) was visible. A
    reader that pages by that order alone never sees it; :meth:`StudyTraceRepository.refresh`
    does, by counting."""

    table: str  # "study_events" or "llm_calls"
    row_id: str
    seq: int | None  # the event's seq; None for a call
    read_through: str  # what had been read when it was not there yet


@dataclass(frozen=True, slots=True)
class TraceRows:
    """One study's rows, as read. Every list is in the table's own order (``seq`` for the
    events, ``created_at`` then ``id`` for the rest)."""

    study: Study
    org: Org | None
    users: dict[uuid.UUID, User]
    runs: list[Run]
    activity_results: list[ActivityResult]
    events: list[StudyEvent]
    calls: list[LlmCall]
    documents: list[Document]
    reviews: list[Review]
    corrections: list[Correction]
    signatures: list[ReportSignature]
    alerts: list[Alert]
    client_errors: list[ClientError]
    gathers: list[GeoGather]
    captures: list[PropertyCapture]
    #: The step pictures (EVAL_REPORT 170): every ``step_pictures`` row, saved or missing.
    pictures: list[StepPicture] = field(default_factory=list)
    seq_holes: SeqHoles = field(default_factory=SeqHoles)
    #: Rows a later read found below what an earlier one had read (``--follow``).
    late: tuple[LateRow, ...] = ()
    #: The database's clock when the rows were read (an open step's age is measured to it).
    read_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@asynccontextmanager
async def read_only(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A session in one transaction that PostgreSQL refuses every write in."""
    async with sessionmaker() as session, session.begin():
        await session.execute(text("SET TRANSACTION READ ONLY"))
        yield session


def _iso(value: datetime) -> str:
    return value.isoformat()


def _user_ids(rows: Iterable[Any], *columns: str) -> set[uuid.UUID]:
    found: set[uuid.UUID] = set()
    for row in rows:
        for column in columns:
            value = getattr(row, column, None)
            if isinstance(value, uuid.UUID):
                found.add(value)
    return found


class StudyTraceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def _all(self, model: Any, *where: Any, order: tuple[Any, ...]) -> list[Any]:
        stmt = select(model).where(*where).order_by(*order)
        return list((await self._session.scalars(stmt)).all())

    async def _events(self, study_id: uuid.UUID, after_seq: int | None) -> list[StudyEvent]:
        where = [StudyEvent.study_id == study_id]
        if after_seq is not None:
            where.append(StudyEvent.seq > after_seq)
        found: list[StudyEvent] = await self._all(StudyEvent, *where, order=(StudyEvent.seq,))
        return found

    async def _calls(self, study_id: uuid.UUID, after: LlmCall | None) -> list[LlmCall]:
        where = [LlmCall.study_id == study_id]
        if after is not None:
            where.append(
                or_(
                    LlmCall.created_at > after.created_at,
                    and_(LlmCall.created_at == after.created_at, LlmCall.id > after.id),
                )
            )
        found: list[LlmCall] = await self._all(
            LlmCall, *where, order=(LlmCall.created_at, LlmCall.id)
        )
        return found

    async def _seq_holes(self, events: list[StudyEvent]) -> SeqHoles:
        """The ``seq`` values inside the study's range that no row holds. The identity is one
        sequence for every study, so another study's events between this study's are not
        holes; a value nobody holds is."""
        if len(events) < 2:
            return SeqHoles()
        low, high = events[0].seq, events[-1].seq
        present = await self._session.scalar(
            select(func.count()).select_from(StudyEvent).where(StudyEvent.seq.between(low, high))
        )
        count = (high - low + 1) - int(present or 0)
        if count <= 0:
            return SeqHoles()
        missing = (
            await self._session.execute(
                text(
                    "SELECT g.seq FROM generate_series(CAST(:low AS bigint), "
                    "CAST(:high AS bigint)) AS g(seq) "
                    "WHERE NOT EXISTS (SELECT 1 FROM study_events e WHERE e.seq = g.seq) "
                    "ORDER BY g.seq LIMIT :limit"
                ),
                {"low": low, "high": high, "limit": MAX_HOLES_LISTED},
            )
        ).scalars()
        return SeqHoles(count=count, values=tuple(int(v) for v in missing))

    async def _small(self, study_id: uuid.UUID) -> dict[str, Any]:
        """The tables read whole on every read: a study has few rows in each."""
        runs: list[Run] = await self._all(
            Run, Run.study_id == study_id, order=(Run.started_at, Run.id)
        )
        results: list[ActivityResult] = []
        if runs:
            results = await self._all(
                ActivityResult,
                ActivityResult.run_id.in_([r.id for r in runs]),
                order=(ActivityResult.created_at, ActivityResult.id),
            )
        return {
            "runs": runs,
            "activity_results": results,
            "documents": await self._all(
                Document, Document.study_id == study_id, order=(Document.created_at, Document.id)
            ),
            "reviews": await self._all(
                Review, Review.study_id == study_id, order=(Review.created_at, Review.id)
            ),
            "corrections": await self._all(
                Correction,
                Correction.study_id == study_id,
                order=(Correction.created_at, Correction.id),
            ),
            "signatures": await self._all(
                ReportSignature,
                ReportSignature.study_id == study_id,
                order=(ReportSignature.signed_at, ReportSignature.id),
            ),
            "alerts": await self._all(
                Alert, Alert.study_id == study_id, order=(Alert.created_at, Alert.id)
            ),
            "client_errors": await self._all(
                ClientError, ClientError.study_id == study_id, order=(ClientError.seq,)
            ),
            "gathers": await self._all(
                GeoGather,
                GeoGather.study_id == study_id,
                order=(GeoGather.created_at, GeoGather.id),
            ),
            "pictures": await self._all(
                StepPicture,
                StepPicture.study_id == study_id,
                order=(StepPicture.created_at, StepPicture.id),
            ),
            "captures": await self._all(
                PropertyCapture,
                PropertyCapture.study_id == study_id,
                order=(PropertyCapture.created_at, PropertyCapture.id),
            ),
        }

    async def _users(self, study: Study, events: list[StudyEvent], small: dict[str, Any]) -> Any:
        ids = {study.created_by}
        ids |= _user_ids(events, "actor_id")
        ids |= _user_ids(small["documents"], "uploaded_by")
        ids |= _user_ids(small["reviews"], "reviewer_id")
        ids |= _user_ids(small["corrections"], "reviewer_id")
        ids |= _user_ids(small["signatures"], "signed_by")
        ids |= _user_ids(small["client_errors"], "user_id")
        ids |= _user_ids(small["gathers"], "requested_by")
        ids |= _user_ids(small["captures"], "requested_by")
        if not ids:
            return {}
        users = (await self._session.scalars(select(User).where(User.id.in_(ids)))).all()
        return {u.id: u for u in users}

    async def load(self, study_id: uuid.UUID) -> TraceRows | None:
        """The study's rows, or None when there is no such study."""
        study = await self._session.get(Study, study_id)
        if study is None:
            return None
        events = await self._events(study_id, None)
        small = await self._small(study_id)
        return TraceRows(
            study=study,
            org=await self._session.get(Org, study.org_id),
            users=await self._users(study, events, small),
            events=events,
            calls=await self._calls(study_id, None),
            seq_holes=await self._seq_holes(events),
            read_at=await self._now(),
            **small,
        )

    async def refresh(self, rows: TraceRows) -> TraceRows:
        """``rows`` with what was written since: the events after its last ``seq``, the calls
        after its last one, and the study row and the small tables read again.

        A row's ``seq`` is taken when it is inserted and its ``created_at`` when its
        transaction began; neither is when it commits. A row can therefore become visible
        after one with a higher ``seq`` has been read (EVAL_REPORT 167). Reading on from the
        last ``seq`` alone would miss it for good, so each read also counts the study's rows
        up to what was already read, and reads them again when the count grew: no row of the
        study is missed, however late it commits, and each one found this way is listed in
        ``late`` (the trace says so, ``event_out_of_order``). The table is append-only, so the
        count only grows."""
        study_id = rows.study.id
        study = await self._session.get(Study, study_id, populate_existing=True)
        assert study is not None  # a study row is never deleted
        late = list(rows.late)
        events, found = await self._late_events(study_id, rows.events)
        late += found
        events = sorted(
            events + await self._events(study_id, rows.events[-1].seq if rows.events else None),
            key=lambda e: e.seq,
        )
        calls, found = await self._late_calls(study_id, rows.calls)
        late += found
        calls = calls + await self._calls(study_id, rows.calls[-1] if rows.calls else None)
        calls.sort(key=lambda c: (c.created_at, c.id))
        small = await self._small(study_id)
        return replace(
            rows,
            study=study,
            users=await self._users(study, events, small),
            events=events,
            calls=calls,
            seq_holes=await self._seq_holes(events),
            late=tuple(late),
            read_at=await self._now(),
            **small,
        )

    async def _late_events(
        self, study_id: uuid.UUID, read: list[StudyEvent]
    ) -> tuple[list[StudyEvent], list[LateRow]]:
        """``read`` with the study's rows that committed below its last ``seq`` since it was
        read (one count; the rows are read again only when it grew)."""
        if not read:
            return list(read), []
        last = read[-1].seq
        below = [StudyEvent.study_id == study_id, StudyEvent.seq <= last]
        count = await self._session.scalar(
            select(func.count()).select_from(StudyEvent).where(*below)
        )
        if int(count or 0) <= len(read):
            return list(read), []
        known = {e.seq for e in read}
        found = [
            e
            for e in await self._all(StudyEvent, *below, order=(StudyEvent.seq,))
            if e.seq not in known
        ]
        late = [LateRow("study_events", str(e.id), e.seq, f"seq {last}") for e in found]
        return [*read, *found], late

    async def _late_calls(
        self, study_id: uuid.UUID, read: list[LlmCall]
    ) -> tuple[list[LlmCall], list[LateRow]]:
        """``read`` with the study's ledger rows that committed at or before its last row's
        time since it was read (paged by ``created_at``, the transaction's start)."""
        if not read:
            return list(read), []
        last = read[-1]
        below = [
            LlmCall.study_id == study_id,
            or_(
                LlmCall.created_at < last.created_at,
                and_(LlmCall.created_at == last.created_at, LlmCall.id <= last.id),
            ),
        ]
        count = await self._session.scalar(select(func.count()).select_from(LlmCall).where(*below))
        if int(count or 0) <= len(read):
            return list(read), []
        known = {c.id for c in read}
        found = [
            c
            for c in await self._all(LlmCall, *below, order=(LlmCall.created_at, LlmCall.id))
            if c.id not in known
        ]
        late = [
            LateRow("llm_calls", str(c.id), None, f"the call recorded at {_iso(last.created_at)}")
            for c in found
        ]
        return [*read, *found], late

    async def _now(self) -> datetime:
        value = await self._session.scalar(select(func.clock_timestamp()))
        assert isinstance(value, datetime)
        return value


__all__ = [
    "MAX_HOLES_LISTED",
    "LateRow",
    "SeqHoles",
    "StudyTraceRepository",
    "TraceRows",
    "read_only",
]
