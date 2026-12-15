"""The property pin and the captures, as the API reads and writes them (migration ``0036``,
docs/api/PROPERTY_CAPTURE.md). The capture worker writes through
:class:`basis.capture.pg_store.PgCaptureStore`.

The pin is written whole with ``If-Match`` on its ``version`` (the intake's pattern):

* a point the engineer sends that differs from the stored one is ``source = engineer``;
* no point clears it (a new address is searched again by the next capture);
* ``confirmed`` needs a point; confirming records who and when; moving the point withdraws an
  earlier confirmation unless the same request confirms it again;
* an unchanged document writes nothing and keeps the version.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from basis.capture.contracts import capture_workflow_id
from basis.db.errors import ConflictError, PreconditionFailedError, constraint_name
from basis.db.models import (
    CAPTURE_ACTIVE_STATUSES,
    CaptureIncident,
    CaptureView,
    Component,
    PropertyCapture,
    PropertyPin,
    SavedStreetView,
)
from basis.db.repositories.study_event import StudyEventRepository

MAX_CAPTURE_PAGE: Final = 50
_ONE_ACTIVE: Final = "uq_property_captures_one_active"


class StreetViewLimitError(ConflictError):
    """The study already has the most saved street views it may keep."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"the study already has {limit} saved street views")
        self.limit = limit


@dataclass(frozen=True, slots=True)
class StreetViewDocument:
    pano_id: str
    heading_deg: float
    pitch_deg: float
    zoom: float
    note: str | None
    label: str | None = None


def _street_view_json(row: SavedStreetView) -> dict[str, Any]:
    return {
        "pano_id": row.pano_id,
        "heading_deg": row.heading_deg,
        "pitch_deg": row.pitch_deg,
        "zoom": row.zoom,
        "note": row.note,
        "label": row.label,
    }


class CaptureActiveError(ConflictError):
    """A capture of the study is already queued, waiting or running."""

    def __init__(self, capture_id: uuid.UUID | None) -> None:
        super().__init__("a capture of this study is already in progress")
        self.capture_id = capture_id


@dataclass(frozen=True, slots=True)
class PinDocument:
    address: str | None
    lat: float | None
    lon: float | None
    confirmed: bool


@dataclass(frozen=True, slots=True)
class PinWrite:
    row: PropertyPin
    version_before: int
    changed: bool


def _pin_json(pin: PropertyPin | None) -> dict[str, Any] | None:
    if pin is None:
        return None
    return {
        "address": pin.address,
        "lat": pin.lat,
        "lon": pin.lon,
        "source": pin.source,
        "confirmed": pin.confirmed,
        "version": pin.version,
    }


class PropertyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ------------------------------------------------------------------ the pin
    async def pin(self, study_id: uuid.UUID) -> PropertyPin | None:
        return await self._session.get(PropertyPin, study_id)

    async def write_pin(
        self,
        study_id: uuid.UUID,
        document: PinDocument,
        *,
        user_id: uuid.UUID,
        precondition: Callable[[int, bool], bool] | None,
        now: datetime | None = None,
    ) -> PinWrite:
        if document.confirmed and document.lat is None:
            raise ValueError("a pin can be confirmed only with a point")
        pin = await self._session.get(PropertyPin, study_id, with_for_update=True)
        version = 0 if pin is None else pin.version
        if precondition is not None and not precondition(version, pin is not None):
            raise PreconditionFailedError("the pin changed", version=version)
        before = _pin_json(pin)
        when = now or datetime.now(UTC)
        point = None if document.lat is None else (document.lat, document.lon)
        if pin is None:
            pin = PropertyPin(
                study_id=study_id,
                address=document.address,
                lat=document.lat,
                lon=document.lon,
                source="engineer",
                confirmed=document.confirmed,
                confirmed_by=user_id if document.confirmed else None,
                confirmed_at=when if document.confirmed else None,
                updated_by=user_id,
                version=1,
            )
            self._session.add(pin)
        else:
            stored = None if pin.lat is None else (pin.lat, pin.lon)
            moved = point != stored
            same = (
                not moved
                and pin.address == document.address
                and pin.confirmed == document.confirmed
            )
            if same:
                return PinWrite(row=pin, version_before=version, changed=False)
            if moved:
                pin.lat, pin.lon = document.lat, document.lon
                pin.source = "engineer"
                # The placement check described the search's point, not this one.
                pin.placement_check = None
                if point is None:
                    pin.place_label = None
            if pin.address != document.address:
                pin.address = document.address
                if not moved and point is not None and pin.source == "search":
                    # The found point belonged to the old address: search the new one.
                    pin.lat = pin.lon = pin.place_label = None
                    pin.placement_check = None
            if document.confirmed and (moved or not pin.confirmed):
                pin.confirmed, pin.confirmed_by, pin.confirmed_at = True, user_id, when
            elif not document.confirmed:
                pin.confirmed, pin.confirmed_by, pin.confirmed_at = False, None, None
            if pin.lat is None:
                pin.confirmed, pin.confirmed_by, pin.confirmed_at = False, None, None
            pin.updated_by = user_id
            pin.version += 1
        await self._session.flush()
        await StudyEventRepository(self._session).record(
            study_id,
            "property.pin_set",
            actor="engineer",
            actor_id=user_id,
            entity_type="property_pin",
            before=before,
            after=_pin_json(pin),
            detail={"version_before": version, "version_after": pin.version},
        )
        await self._session.refresh(pin)
        return PinWrite(row=pin, version_before=version, changed=True)

    # ------------------------------------------------------------------ captures
    async def active_capture(self, study_id: uuid.UUID) -> PropertyCapture | None:
        return await self._session.scalar(
            select(PropertyCapture).where(
                PropertyCapture.study_id == study_id,
                PropertyCapture.status.in_(CAPTURE_ACTIVE_STATUSES),
            )
        )

    async def recent_successes(
        self, study_id: uuid.UUID, *, since: datetime, limit: int = 5
    ) -> list[PropertyCapture]:
        """The study's captures that succeeded since ``since``, newest first (the route keeps
        the first whose views were taken at the pin's current point)."""
        rows = await self._session.scalars(
            select(PropertyCapture)
            .where(
                PropertyCapture.study_id == study_id,
                PropertyCapture.status == "succeeded",
                PropertyCapture.finished_at >= since,
            )
            .order_by(PropertyCapture.finished_at.desc())
            .limit(limit)
        )
        return list(rows)

    async def create_capture(
        self, study_id: uuid.UUID, *, user_id: uuid.UUID, pin_version: int
    ) -> PropertyCapture:
        capture_id = uuid.uuid4()
        try:
            async with self._session.begin_nested():
                row = PropertyCapture(
                    id=capture_id,
                    study_id=study_id,
                    requested_by=user_id,
                    status="queued",
                    pin_version=pin_version,
                    workflow_id=capture_workflow_id(capture_id),
                )
                self._session.add(row)
                await self._session.flush()
        except IntegrityError as exc:
            if constraint_name(exc) == _ONE_ACTIVE:
                active = await self.active_capture(study_id)
                raise CaptureActiveError(None if active is None else active.id) from exc
            raise
        await StudyEventRepository(self._session).record(
            study_id,
            "capture.requested",
            actor="engineer",
            actor_id=user_id,
            entity_type="property_capture",
            entity_id=row.id,
            detail={"capture_id": str(row.id), "pin_version": pin_version},
        )
        await self._session.refresh(row)
        return row

    async def mark_unstarted(
        self, capture_id: uuid.UUID, *, code: str, reason: str, now: datetime | None = None
    ) -> None:
        row = await self._session.get(PropertyCapture, capture_id, with_for_update=True)
        if row is None or row.status != "queued":
            return
        row.status, row.code, row.reason = "failed", code, reason
        row.finished_at = now or datetime.now(UTC)
        await StudyEventRepository(self._session).record(
            row.study_id,
            "capture.failed",
            actor="system",
            entity_type="property_capture",
            entity_id=row.id,
            code=code,
            detail={"capture_id": str(row.id), "reason": reason},
        )

    async def captures(self, study_id: uuid.UUID, *, limit: int = 20) -> list[PropertyCapture]:
        if not 1 <= limit <= MAX_CAPTURE_PAGE:
            raise ValueError(f"limit must be between 1 and {MAX_CAPTURE_PAGE}")
        rows = await self._session.scalars(
            select(PropertyCapture)
            .where(PropertyCapture.study_id == study_id)
            .order_by(PropertyCapture.created_at.desc(), PropertyCapture.id)
            .limit(limit)
        )
        return list(rows.all())

    async def capture(self, study_id: uuid.UUID, capture_id: uuid.UUID) -> PropertyCapture | None:
        row = await self._session.get(PropertyCapture, capture_id)
        return row if row is not None and row.study_id == study_id else None

    async def views(self, capture_id: uuid.UUID) -> list[CaptureView]:
        rows = await self._session.scalars(
            select(CaptureView)
            .where(CaptureView.capture_id == capture_id)
            .order_by(CaptureView.captured_at, CaptureView.label)
        )
        return list(rows.all())

    async def view(self, study_id: uuid.UUID, view_id: uuid.UUID) -> CaptureView | None:
        row = await self._session.get(CaptureView, view_id)
        return row if row is not None and row.study_id == study_id else None

    # ------------------------------------------------------------------ saved street views
    async def street_views(self, study_id: uuid.UUID) -> list[SavedStreetView]:
        rows = await self._session.scalars(
            select(SavedStreetView)
            .where(SavedStreetView.study_id == study_id)
            .order_by(SavedStreetView.created_at, SavedStreetView.id)
        )
        return list(rows.all())

    async def street_view(self, study_id: uuid.UUID, view_id: uuid.UUID) -> SavedStreetView | None:
        row = await self._session.get(SavedStreetView, view_id)
        return row if row is not None and row.study_id == study_id else None

    async def has_component_label(self, study_id: uuid.UUID, label: str) -> bool:
        """Whether any component of the study, in any revision, carries ``label``: the rows a
        saved view can be for."""
        found = await self._session.scalar(
            select(Component.id)
            .where(Component.study_id == study_id, Component.label == label)
            .limit(1)
        )
        return found is not None

    async def save_street_view(
        self, study_id: uuid.UUID, doc: StreetViewDocument, *, user_id: uuid.UUID, limit: int
    ) -> SavedStreetView:
        """Save one view, refusing past ``limit`` per study. Two saves of the same study take
        turns on a transaction-scoped advisory lock, so the count each one reads is final
        until it commits (a race test proves it)."""
        await self._session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"saved_street_views:{study_id}"},
        )
        count = await self._session.scalar(
            select(func.count())
            .select_from(SavedStreetView)
            .where(SavedStreetView.study_id == study_id)
        )
        if (count or 0) >= limit:
            raise StreetViewLimitError(limit)
        row = SavedStreetView(
            study_id=study_id,
            pano_id=doc.pano_id,
            heading_deg=doc.heading_deg,
            pitch_deg=doc.pitch_deg,
            zoom=doc.zoom,
            note=doc.note,
            label=doc.label,
            saved_by=user_id,
        )
        self._session.add(row)
        await self._session.flush()
        await StudyEventRepository(self._session).record(
            study_id,
            "property.street_view_saved",
            actor="engineer",
            actor_id=user_id,
            entity_type="saved_street_view",
            entity_id=row.id,
            after=_street_view_json(row),
        )
        await self._session.refresh(row)
        return row

    async def remove_street_view(
        self, study_id: uuid.UUID, view_id: uuid.UUID, *, user_id: uuid.UUID
    ) -> bool:
        row = await self.street_view(study_id, view_id)
        if row is None:
            return False
        before = _street_view_json(row)
        await self._session.delete(row)
        await self._session.flush()
        await StudyEventRepository(self._session).record(
            study_id,
            "property.street_view_removed",
            actor="engineer",
            actor_id=user_id,
            entity_type="saved_street_view",
            entity_id=view_id,
            before=before,
        )
        return True

    # ------------------------------------------------------------------ operators
    async def incidents(self, *, limit: int = 100) -> list[CaptureIncident]:
        rows = await self._session.scalars(
            select(CaptureIncident).order_by(CaptureIncident.last_seen_at.desc()).limit(limit)
        )
        return list(rows.all())
