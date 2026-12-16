"""Which sources each study's outside measurements stand on, across firms, for the platform
operators (``GET /v1/ops/measure-sources``, docs/api/MEASURE_SOURCES.md, EVAL_REPORT 161).

Read-only, and it stores nothing of its own: one page of studies, newest first, and for those
studies what the tables already hold. The pin (``property_pins``: placed, confirmed, the
typed-address check), the newest gather of the public records (``geo_gathers``: status, and
its lidar read through :func:`basis.geo.trace.lidar_trace`), the counts of captures and saved
street views, and the roof, siding and gutter rows of the study's current revision
(``takeoffs.inputs``): how many stand on a lidar draft, how many the lidar did not draft, and
why. Seven queries a page whatever its size; no row of another table is read one study at a time.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.db.models import (
    Asset,
    GeoGather,
    Org,
    PropertyCapture,
    PropertyPin,
    SavedStreetView,
    Study,
    Takeoff,
)
from basis.domain import earth_drafts as ed
from basis.domain import measure_drafts as md
from basis.geo import trace

MAX_MEASURE_SOURCE_PAGE: Final = 100
DEFAULT_MEASURE_SOURCE_PAGE: Final = 50
#: The takeoff rows a building shell drafts: the outside quantities this view counts.
EXTERIOR_LABELS: Final = tuple(md.EXTERIOR_ERROR_PCT)
NOT_USED: Final = "draft_not_used"
NOT_USED_CODE: Final = "draft_not_used_code"
MEASURED_WITH: Final = "measured_with_asset"  # a second row of a quantity measured once
SAME_POINT_M: Final = 1.0  # as the property routes decide a gather is the pin's


@dataclass(frozen=True, slots=True)
class PinSummary:
    placed: bool
    confirmed: bool
    check: str | None
    check_code: str | None


@dataclass(frozen=True, slots=True)
class GatherSummary:
    id: uuid.UUID
    status: str
    code: str | None
    requested_at: datetime
    finished_at: datetime | None
    stale: bool
    #: :func:`basis.geo.trace.lidar_trace` of a succeeded gather (with the record's own
    #: ``settings``, null for a gather made before they were stored); None while it has not
    #: succeeded.
    lidar: dict[str, Any] | None


@dataclass(frozen=True, slots=True)
class Reason:
    reason: str
    code: str | None
    rows: int


@dataclass(frozen=True, slots=True)
class ExteriorRows:
    rows: int = 0
    from_lidar_draft: int = 0
    drafts_unverified: int = 0
    not_drafted: int = 0
    reasons: tuple[Reason, ...] = ()
    # EVAL_REPORT 176: rows drafted from the aerial 3D surface where there was no lidar (last,
    # so the fields before keep their places).
    from_earth_draft: int = 0


@dataclass(frozen=True, slots=True)
class MeasureSource:
    study: Study
    firm_name: str | None
    pin: PinSummary | None
    gathers: int
    gather: GatherSummary | None
    captures: int
    captures_succeeded: int
    saved_street_views: int
    exterior: ExteriorRows


@dataclass(frozen=True, slots=True)
class MeasureSourcePage:
    items: list[MeasureSource] = field(default_factory=list)
    next_cursor: str | None = None


def encode_cursor(study: Study) -> str:
    """The keyset cursor after ``study``: its sort key, ``<created_at>|<id>``."""
    return f"{study.created_at.astimezone(UTC).isoformat()}|{study.id}"


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """``(created_at, id)`` of a cursor; ``ValueError`` when it is not one this list issued
    (a time without an offset, or one that does not exist in UTC, included)."""
    when, sep, ident = cursor.partition("|")
    if not sep:
        raise ValueError("not a cursor")
    parsed = datetime.fromisoformat(when)
    if parsed.tzinfo is None:
        raise ValueError("a cursor's time carries its offset")
    try:
        at = parsed.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("a cursor's time is a real time") from exc
    if str(uuid.UUID(ident)) != ident:
        raise ValueError("a cursor's id is written as the list wrote it")
    return at, uuid.UUID(ident)


def _near(lat1: float, lon1: float, lat2: float, lon2: float) -> bool:
    north = math.radians(lat2 - lat1) * 6_371_008.8
    east = math.radians(lon2 - lon1) * 6_371_008.8 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(north, east) <= SAME_POINT_M


def pin_summary(pin: PropertyPin | None) -> PinSummary | None:
    if pin is None:
        return None
    check = pin.placement_check if isinstance(pin.placement_check, Mapping) else {}
    status, code = check.get("status"), check.get("code")
    return PinSummary(
        placed=pin.lat is not None and pin.lon is not None,
        confirmed=bool(pin.confirmed),
        check=status if isinstance(status, str) else None,
        check_code=code if isinstance(code, str) else None,
    )


def gather_summary(gather: GeoGather | None, pin: PropertyPin | None) -> GatherSummary | None:
    if gather is None:
        return None
    lidar: dict[str, Any] | None = None
    if gather.status == "succeeded":
        lidar = trace.lidar_trace(gather.sources, gather.lidar)
        stored = gather.lidar.get(trace.SETTINGS) if isinstance(gather.lidar, Mapping) else None
        lidar[trace.SETTINGS] = dict(stored) if isinstance(stored, Mapping) else None
    stale = pin is not None and (
        pin.lat is None or pin.lon is None or not _near(gather.lat, gather.lon, pin.lat, pin.lon)
    )
    return GatherSummary(
        id=gather.id,
        status=gather.status,
        code=gather.code,
        requested_at=gather.created_at,
        finished_at=gather.finished_at,
        stale=stale,
        lidar=lidar,
    )


def exterior_rows(inputs: Sequence[Any]) -> ExteriorRows:
    """The roof, siding and gutter rows of one revision, from their takeoffs' ``inputs``.

    A row *stands on a lidar draft* when its inputs keep a draft's record drawn from the lidar
    shell (still pending, verified, or replaced by the engineer's own measurement: the record
    stays either way); on the aerial 3D surface's the same way (``from_earth_draft``, EVAL_REPORT
    176); ``drafts_unverified`` counts the pending ones of both. A row the lidar *did not
    draft* carries ``draft_not_used``; the reasons are grouped as written, most rows first. A
    second row of a quantity measured once (quantity 0, naming the first) is not counted."""
    rows = drafted = earth = pending = 0
    reasons: dict[tuple[str, str | None], int] = {}
    for item in inputs:
        if not isinstance(item, Mapping) or MEASURED_WITH in item:
            continue
        rows += 1
        record = item.get(md.DRAFT)
        drawn = record.get("drawn_by") if isinstance(record, Mapping) else None
        if drawn in (md.SHELL_DRAWN_BY, ed.DRAWN_BY):
            assert isinstance(record, Mapping)
            if drawn == md.SHELL_DRAWN_BY:
                drafted += 1
            else:
                earth += 1
            pending += 1 if md.pending(record) else 0
            continue
        why = item.get(NOT_USED)
        if isinstance(why, str):
            code = item.get(NOT_USED_CODE)
            key = (why, code if isinstance(code, str) else None)
            reasons[key] = reasons.get(key, 0) + 1
    ordered = sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1] or ""))
    return ExteriorRows(
        rows=rows,
        from_lidar_draft=drafted,
        from_earth_draft=earth,
        drafts_unverified=pending,
        not_drafted=sum(reasons.values()),
        reasons=tuple(Reason(why, code, n) for (why, code), n in ordered),
    )


class MeasureSourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def page(
        self,
        *,
        org_id: uuid.UUID | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_MEASURE_SOURCE_PAGE,
    ) -> MeasureSourcePage:
        """One page of studies, newest first (``created_at`` then ``id``, descending), of one
        firm when ``org_id`` is given, archived studies included. ``ValueError`` for a cursor
        this list did not issue."""
        if not 1 <= limit <= MAX_MEASURE_SOURCE_PAGE:
            raise ValueError(f"limit must be between 1 and {MAX_MEASURE_SOURCE_PAGE}")
        stmt = select(Study, Org.name).join(Org, Org.id == Study.org_id, isouter=True)
        if org_id is not None:
            stmt = stmt.where(Study.org_id == org_id)
        if cursor is not None:
            at, after = decode_cursor(cursor)
            stmt = stmt.where(
                (Study.created_at < at) | ((Study.created_at == at) & (Study.id < after))
            )
        stmt = stmt.order_by(Study.created_at.desc(), Study.id.desc()).limit(limit + 1)
        found = (await self._session.execute(stmt)).tuples().all()
        page = found[:limit]
        if not page:
            return MeasureSourcePage()
        ids = [study.id for study, _ in page]
        pins = await self._pins(ids)
        newest, gathers = await self._gathers(ids)
        captures = await self._captures(ids)
        street = await self._street_views(ids)
        rows = await self._exterior(page)
        items = [
            MeasureSource(
                study=study,
                firm_name=firm,
                pin=pin_summary(pins.get(study.id)),
                gathers=gathers.get(study.id, 0),
                gather=gather_summary(newest.get(study.id), pins.get(study.id)),
                captures=captures.get(study.id, (0, 0))[0],
                captures_succeeded=captures.get(study.id, (0, 0))[1],
                saved_street_views=street.get(study.id, 0),
                exterior=exterior_rows(rows.get(study.id, ())),
            )
            for study, firm in page
        ]
        return MeasureSourcePage(
            items=items,
            next_cursor=encode_cursor(page[-1][0]) if len(found) > limit else None,
        )

    async def _pins(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, PropertyPin]:
        rows = await self._session.scalars(select(PropertyPin).where(PropertyPin.study_id.in_(ids)))
        return {pin.study_id: pin for pin in rows}

    async def _gathers(
        self, ids: Sequence[uuid.UUID]
    ) -> tuple[dict[uuid.UUID, GeoGather], dict[uuid.UUID, int]]:
        """Each study's newest gather (as ``GET .../property/public`` picks it: by
        ``created_at``, whatever its status) and how many it has."""
        newest = await self._session.scalars(
            select(GeoGather)
            .where(GeoGather.study_id.in_(ids))
            .distinct(GeoGather.study_id)
            .order_by(GeoGather.study_id, GeoGather.created_at.desc(), GeoGather.id)
        )
        counts = await self._session.execute(
            select(GeoGather.study_id, func.count())
            .where(GeoGather.study_id.in_(ids))
            .group_by(GeoGather.study_id)
        )
        return {g.study_id: g for g in newest}, {sid: int(n) for sid, n in counts.tuples()}

    async def _captures(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int]]:
        rows = await self._session.execute(
            select(
                PropertyCapture.study_id,
                func.count(),
                func.count().filter(PropertyCapture.status == "succeeded"),
            )
            .where(PropertyCapture.study_id.in_(ids))
            .group_by(PropertyCapture.study_id)
        )
        return {sid: (int(n), int(ok)) for sid, n, ok in rows.tuples()}

    async def _street_views(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
        rows = await self._session.execute(
            select(SavedStreetView.study_id, func.count())
            .where(SavedStreetView.study_id.in_(ids))
            .group_by(SavedStreetView.study_id)
        )
        return {sid: int(n) for sid, n in rows.tuples()}

    async def _exterior(self, page: Sequence[tuple[Study, Any]]) -> dict[uuid.UUID, list[Any]]:
        """The inputs of each study's roof, siding and gutter takeoffs at its current
        revision (``studies.revision``), in the order the rows were written."""
        ids = [study.id for study, _ in page]
        rows = await self._session.execute(
            select(Takeoff.study_id, Takeoff.inputs)
            .join(Asset, (Asset.id == Takeoff.asset_id) & (Asset.study_id == Takeoff.study_id))
            .join(Study, Study.id == Asset.study_id)
            .where(
                Takeoff.study_id.in_(ids),
                Asset.revision == Study.revision,
                Takeoff.inputs["component"].astext.in_(EXTERIOR_LABELS),
            )
            .order_by(Takeoff.study_id, Takeoff.created_at, Takeoff.id)
        )
        out: dict[uuid.UUID, list[Any]] = {}
        for study_id, inputs in rows.tuples():
            out.setdefault(study_id, []).append(inputs)
        return out


__all__ = [
    "DEFAULT_MEASURE_SOURCE_PAGE",
    "EXTERIOR_LABELS",
    "MAX_MEASURE_SOURCE_PAGE",
    "ExteriorRows",
    "GatherSummary",
    "MeasureSource",
    "MeasureSourcePage",
    "MeasureSourceRepository",
    "PinSummary",
    "Reason",
    "decode_cursor",
    "encode_cursor",
    "exterior_rows",
    "gather_summary",
    "pin_summary",
]
