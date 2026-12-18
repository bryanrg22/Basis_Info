"""Public geographic sources of a study's property (docs/api/PUBLIC_GEO.md, EVAL_REPORT 101).

* ``GET /v1/studies/{id}/property/public`` (viewer): the newest gather, its current public view
  and the history (one view per year), the parcels, the site check against the appraisal
  (computed when read, so a later extraction is checked too) and the lidar summary, each with
  its source and credit.
* ``POST /v1/studies/{id}/property/public`` (engineer): gather. 409 ``geo-off`` while
  ``PUBLIC_GEO`` is off, 422 ``geo-no-point`` without a point on the pin, 409
  ``geo-in-progress`` while one is queued or running, 200 with the recent gather when the same
  pin was gathered within ``GEO_RECENT_HOURS`` (unless ``force``), else 202. The row is committed
  first, then the workflow started; when the start fails the row is marked failed
  (``E.GEO_UNAVAILABLE``) and the answer is 503. ``POST .../property/captures`` also queues one
  (basis.geo.starter.CaptureStarterWithGeo).
* ``GET .../property/public/views/{view_id}/image`` (viewer): the image, ``ETag`` its sha256.
* ``GET /v1/ops/geo-incidents`` (operators): failures grouped by code and source.
"""

from __future__ import annotations

import calendar
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Final

from fastapi import Depends, Header, Path, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from basis.activities.draft_inputs import exterior_source, shell_options
from basis.api.errors import Conflict, NotFound, ServiceUnavailable, Unprocessable
from basis.api.operators import require_operator
from basis.api.routes.common import get_storage, problems, read_router, write_router
from basis.api.routes.property_capture import same_point
from basis.api.schemas.public_geo import (
    GatherIn,
    GatherOut,
    GeoIncidentListOut,
    GeoIncidentOut,
    LidarOut,
    ParcelOut,
    PublicPropertyOut,
    PublicViewOut,
    SiteCheckOut,
    SourceDatesOut,
)
from basis.api.users import (
    CurrentUserDep,
    SessionmakerDep,
    StudyIdPath,
    require_study_access,
    study_access,
)
from basis.capture import street
from basis.config import Settings
from basis.db.enums import OrgRole
from basis.db.models import CaptureView, GeoGather, GeoParcel, GeoView, PropertyCapture, PropertyPin
from basis.db.repositories import VisibleStudy
from basis.db.repositories.public_geo import GeoActiveError, PublicGeoRepository
from basis.db.repositories.room import RoomRepository
from basis.db.session import SessionDep, session_scope
from basis.domain import measure_drafts as md
from basis.errors.catalogue import BY_CODE
from basis.errors.codes import E
from basis.geo import facade, photo_walls, source_dates
from basis.geo.geometry import M2_PER_ACRE, SQFT_PER_M2, from_mercator
from basis.geo.site_check import check
from basis.geo.starter import GeoStarter, GeoStartError
from basis.storage import ObjectNotFound, Storage
from basis.vision.schemas import RoomType

logger = logging.getLogger(__name__)

reads = read_router(tags=["property"])
writes = write_router(tags=["property"])
ops_reads = read_router(tags=["ops"])

ViewerStudy = Annotated[VisibleStudy, Depends(study_access(OrgRole.VIEWER))]
ViewIdPath = Annotated[uuid.UUID, Path(description="Public view id.")]

MESSAGES: Final = {
    "queued": "Public records are queued.",
    "running": "Gathering public records.",
    "succeeded": "Public records are ready.",
}


def _message(row: GeoGather) -> str:
    if row.status in MESSAGES:
        return MESSAGES[row.status]
    return row.reason or "The public records could not be gathered; ask for them again."


def _gather_out(row: GeoGather, pin: PropertyPin | None) -> GatherOut:
    return GatherOut(
        id=row.id,
        status=row.status,  # type: ignore[arg-type]
        code=row.code,
        message=_message(row),
        requested_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        pin_version=row.pin_version,
        stale=gather_is_stale(row, pin),
        sources=list(row.sources or []),
    )


def gather_is_stale(row: GeoGather, pin: PropertyPin | None) -> bool:
    """Gathered at another point than the pin's current one (more than 1 m away). A
    confirmation or an address edit raises the pin's version without moving the point and
    leaves the gather current, as for the capture's views."""
    if pin is None:
        return False
    if pin.lat is None or pin.lon is None:
        return True
    return not same_point(row.lat, row.lon, pin.lat, pin.lon)


def _view_out(view: GeoView, stale: bool, outcomes: object = None) -> PublicViewOut:
    west, south = from_mercator(view.bbox[0], view.bbox[1])
    east, north = from_mercator(view.bbox[2], view.bbox[3])
    taken = _view_taken(view, outcomes)
    return PublicViewOut.model_validate(
        {
            **{n: getattr(view, n) for n in PublicViewOut.model_fields if hasattr(view, n)},
            "bbox": list(view.bbox),
            "bbox_lonlat": [west, south, east, north],
            "stale": stale,
            "taken": None if taken is None else taken.record(),
        }
    )


def _view_taken(view: GeoView, outcomes: object) -> source_dates.Captured | None:
    """The view's date as its gather's outcome stored it (``GEO_SOURCE_DATES``, EVAL_REPORT
    178): the outcome of the same source, kind and year that stored a picture."""
    if not isinstance(outcomes, list):
        return None
    for outcome in outcomes:
        if (
            isinstance(outcome, dict)
            and outcome.get("source") == view.source_id
            and outcome.get("kind") == view.kind
            and outcome.get("year") == view.year
            and outcome.get("status") == "ok"
        ):
            found = source_dates.from_record(outcome.get("captured"))
            if found is not None:
                return found
    return None


async def _source_dates(
    session: SessionDep, row: GeoGather, parcels: list[GeoParcel]
) -> SourceDatesOut | None:
    """When each source was captured, side by side (EVAL_REPORT 178): the gather's dates, a
    parcel under the pin (no date Basis reads), and the newest succeeded Google Earth
    capture's imagery date. None without a succeeded gather."""
    if row.status != "succeeded":
        return None
    dates = source_dates.gather_sources(row.lidar, row.sources)
    under = next((p for p in parcels if p.under_pin), None)
    if under is not None:
        dates.append(source_dates.parcel_captured(under.source_id))
    capture = await session.scalar(
        select(PropertyCapture)
        .where(PropertyCapture.study_id == row.study_id, PropertyCapture.status == "succeeded")
        .order_by(PropertyCapture.created_at.desc(), PropertyCapture.id)
        .limit(1)
    )
    if capture is not None:
        views = list(
            await session.scalars(
                select(CaptureView)
                .where(CaptureView.capture_id == capture.id, CaptureView.kind != "street")
                .order_by(CaptureView.label)
            )
        )
        if views:
            dates.append(
                source_dates.earth_captured(
                    views[0].source, [(v.imagery_on, v.imagery_date_note) for v in views]
                )
            )
    return SourceDatesOut(
        sources=[d.record() for d in dates],  # type: ignore[misc]
        spread=source_dates.spread(dates),
    )


def _parcel_out(p: GeoParcel) -> ParcelOut:
    return ParcelOut.model_validate(
        {
            **{n: getattr(p, n) for n in ParcelOut.model_fields if hasattr(p, n)},
            "area_sqft": p.area_m2 * SQFT_PER_M2,
            "area_acres": p.area_m2 / M2_PER_ACRE,
        }
    )


def _shell_out(record: object) -> dict[str, object] | None:
    """The stored shell (``basis.geo.shell.as_record``) as the API shows it, with each compass
    side's width (``basis.geo.facade.sides``, EVAL_REPORT 111); None when there is none."""
    if not isinstance(record, dict):
        return None
    ring = record.get("wall_outline") or []
    found: list[dict[str, object]] = []
    if isinstance(ring, list) and len(ring) >= 3:
        metres = _ring_metres(ring)
        found = [
            {"side": n, "azimuth_deg": round(a, 2), "width_m": w, "edges": e}
            for n, a, w, e in facade.sides(metres)
        ]
        _own_heights(found, record)
    return {
        "code": record.get("code"),
        "wall_outline": ring if isinstance(ring, list) else [],
        "overhang_m": record.get("overhang_m"),
        "perimeter_m": record.get("perimeter_m"),
        "eave_main_m": record.get("eave_main_m"),
        "sides": found,
        "kept_to_footprint": isinstance(record.get("kept_to_footprint"), dict),
    }


def _ring_metres(ring: list[list[float]], *extra: tuple[float, float]) -> list[tuple[float, float]]:
    """The wall outline's ``[lon, lat]`` corners in metres east and north of its first corner
    (the plane the sides are measured in), followed by any ``extra`` ``(lon, lat)`` points in
    the same plane (:func:`basis.domain.measure_drafts.wall_ring_m`)."""
    return md.wall_ring_m(ring, *extra)


def photo_walls_out(
    shell: dict[str, object],
    camera: tuple[float, float] | None,
    taken: source_dates.Captured | None,
    groups: list[tuple[uuid.UUID, str]],
) -> None:
    """Which side faces the street and which outside photo groups show each side
    (``GEO_PHOTO_WALLS``, EVAL_REPORT 180), added to a shell as :func:`_shell_out` gives it.
    ``camera`` is the street picture's ``(lon, lat)`` (None: no street picture with one),
    ``taken`` its date, ``groups`` the study's outside photo groups ``(room id, name)``. A
    shell with no wall outline is left as it was."""
    ring = shell.get("wall_outline")
    sides = shell.get("sides")
    if not isinstance(ring, list) or len(ring) < 3 or not isinstance(sides, list) or not sides:
        return
    if camera is None:
        walls = _ring_metres(ring)
        point = None
    else:
        *walls, point = _ring_metres(ring, camera)
    front = photo_walls.street_side(walls, point)
    shell["street"] = {
        "side": front.side,
        "bearing_deg": None if front.bearing_deg is None else round(front.bearing_deg, 1),
        "off_deg": None if front.off_deg is None else round(front.off_deg, 1),
        "distance_m": None if front.distance_m is None else round(front.distance_m, 1),
        "code": front.code,
        "why": front.why,
        "taken": None if taken is None else taken.record(),
    }
    known = front if front.side is not None else None
    named = photo_walls.views(known, walls)
    by_side: dict[str, list[dict[str, object]]] = {}
    untied: list[dict[str, object]] = []
    for room_id, name in groups:
        wall = photo_walls.tie(name, walls, known)
        if wall is None:
            why = photo_walls.untied(name, walls, known) or "no side"
            untied.append({"room_id": room_id, "name": name, "why": why})
            continue
        by_side.setdefault(wall.side, []).append(
            {"room_id": room_id, "name": name, "word": wall.word, "tied_by": wall.tied_by}
        )
    for side in sides:
        if not isinstance(side, dict):
            continue
        name = str(side.get("side"))
        side["view"] = named.get(name)
        side["faces_street"] = None if known is None else name == known.side
        side["photo_groups"] = by_side.get(name, [])
    shell["photo_groups_untied"] = untied


async def _photo_walls_inputs(
    session: SessionDep, study_id: uuid.UUID, revision: int
) -> tuple[tuple[float, float] | None, source_dates.Captured | None, list[tuple[uuid.UUID, str]]]:
    """The newest succeeded capture's street picture (its camera ``(lon, lat)`` and date) and
    the outside photo groups of the study's current revision, for :func:`photo_walls_out`."""
    camera, taken = await street_camera(session, study_id)
    rooms = await RoomRepository(session).list_for_revision(study_id, revision)
    groups = [(r.id, r.name) for r in rooms if r.room_type == RoomType.EXTERIOR]
    return camera, taken, groups


async def street_camera(
    session: AsyncSession, study_id: uuid.UUID
) -> tuple[tuple[float, float] | None, source_dates.Captured | None]:
    """The newest succeeded capture's street picture: its camera ``(lon, lat)`` and its date
    (EVAL_REPORT 180 and 183); ``(None, None)`` without one."""
    camera: tuple[float, float] | None = None
    taken: source_dates.Captured | None = None
    capture = await session.scalar(
        select(PropertyCapture)
        .where(PropertyCapture.study_id == study_id, PropertyCapture.status == "succeeded")
        .order_by(PropertyCapture.created_at.desc(), PropertyCapture.id)
        .limit(1)
    )
    if capture is not None:
        view = await session.scalar(
            select(CaptureView)
            .where(
                CaptureView.capture_id == capture.id,
                CaptureView.kind == "street",
                CaptureView.camera_lat.is_not(None),
            )
            .order_by(CaptureView.label)
            .limit(1)
        )
        if view is not None and view.camera_lat is not None and view.camera_lon is not None:
            camera = (view.camera_lon, view.camera_lat)
            month = street.month_of(view.imagery_date)
            if view.imagery_on is None and month is not None:
                # EVAL_REPORT 183: the panorama's own record gives a year and a month.
                first = date(month[0], month[1], 1)
                last = date(month[0], month[1], calendar.monthrange(*month)[1])
                taken = source_dates.span(
                    view.source,
                    source_dates.STREET,
                    first,
                    last,
                    "published",
                    view.imagery_date_note or street.LOOKUP_DATE_NOTE,
                )
            elif view.imagery_on is not None:
                taken = source_dates.day(
                    view.source,
                    source_dates.STREET,
                    view.imagery_on,
                    "published",
                    "the date the street viewer showed for the panorama",
                )
            else:
                taken = source_dates.unknown(
                    view.source,
                    source_dates.STREET,
                    view.imagery_date_note or "the capture read no date for the street picture",
                )
    return camera, taken


def _own_heights(found: list[dict[str, object]], record: dict[str, object]) -> None:
    """Each side's own ground and wall height, where the gather kept the sides' ground
    (``GEO_SHELL_SIDE_GRADES``, EVAL_REPORT 153). A shell stored without it is left as it was."""
    kept = record.get("side_grades")
    eave = record.get("eave_main_m")
    if not isinstance(kept, dict) or not isinstance(eave, (int, float)):
        return
    grades: dict[object, object] = {}
    for row in kept.get("sides") or []:
        if isinstance(row, dict):
            grades[row.get("side")] = row.get("grade_m")
    for side in found:
        if side["side"] not in grades:
            continue
        grade = grades[side["side"]]
        own = float(grade) if isinstance(grade, (int, float)) else None
        side["grade_m"] = own
        side["wall_height_m"] = facade.side_height_m(float(eave), own, facade.side_grade_rule(kept))


def _lidar_out(
    summary: dict[str, object] | None,
    walls: md.BuildingWalls | None = None,
    photos: tuple[
        tuple[float, float] | None,
        source_dates.Captured | None,
        list[tuple[uuid.UUID, str]],
    ]
    | None = None,
    rulers: dict[str, md.SideRuler] | None = None,
) -> LidarOut | None:
    if not summary:
        return None
    building = summary.get("building")
    if isinstance(building, dict):
        building = {**building, "footprint_sqft": float(building["footprint_m2"]) * SQFT_PER_M2}
    shell = _shell_out(summary.get("shell"))
    if shell is not None and walls is not None:
        shell["building_walls"] = {**walls.body(), "gross_sf": float(walls.gross_sf)}
    sides = None if shell is None else shell.get("sides")
    if rulers and isinstance(sides, list):
        for side in sides:
            if isinstance(side, dict) and side.get("side") in rulers:
                side["ruler"] = rulers[str(side["side"])].body()
    if shell is not None and photos is not None:
        photo_walls_out(shell, *photos)
    return LidarOut.model_validate(
        {
            **summary,
            "building": building,
            "shell": shell,
            "captured": _date_of(summary.get("captured")),
            "dates": _lidar_dates(summary.get("dates")),
        }
    )


def _date_of(value: object) -> dict[str, object] | None:
    """A stored date as the API shows it; None for none or a malformed one."""
    found = source_dates.from_record(value)
    return None if found is None else found.record()


def _lidar_dates(value: object) -> dict[str, object] | None:
    """The lidar record's ``dates`` (``GEO_SOURCE_DATES``), each part read as a date."""
    if not isinstance(value, dict):
        return None
    unit, disagrees = value.get("work_unit"), value.get("disagrees")
    return {
        "points": _date_of(value.get("points")),
        "published": _date_of(value.get("published")),
        "name": _date_of(value.get("name")),
        "work_unit": unit if isinstance(unit, str) else None,
        "disagrees": disagrees if isinstance(disagrees, str) else None,
    }


async def _building_walls(
    session: SessionDep, study_id: uuid.UUID, gather_id: uuid.UUID, settings: Settings
) -> tuple[md.BuildingWalls | None, dict[str, md.SideRuler] | None]:
    """The building's walls for a facade measurement (EVAL_REPORT 157) and each side as a wall
    photo's ruler (EVAL_REPORT 186), when ``GEO_FACADE`` is on and this gather's shell is the
    one the exterior drafts would use; ``(None, None)`` otherwise."""
    if not settings.geo_facade:
        return None, None
    source, _ = await exterior_source(session, study_id)
    if source is None or source.gather_id != str(gather_id):
        return None, None
    walls = md.building_walls(source, **shell_options(settings))
    rulers = md.side_rulers(source, **shell_options(settings))
    return (
        None if isinstance(walls, str) else walls,
        None if isinstance(rulers, str) else rulers,
    )


@reads.get(
    "/studies/{study_id}/property/public",
    summary="The property's public records: images, parcels, lidar",
    description="The newest gather of the public sources: the current public top-down view, "
    "one view per year, the parcel under the pin (and the owner's adjacent ones), the check of "
    "the parcel's area against the appraisal's site area, and the lidar heights and footprint, "
    "each with its source, credit and terms.",
)
async def get_public(
    access: ViewerStudy, session: SessionDep, request: Request
) -> PublicPropertyOut:
    settings: Settings = request.app.state.settings
    repo = PublicGeoRepository(session)
    pin = await repo.pin(access.study.id)
    row = await repo.newest(access.study.id)
    if row is None:
        return PublicPropertyOut(
            enabled=settings.public_geo,
            gather=None,
            current=None,
            history=[],
            parcels=[],
            site_check=None,
            lidar=None,
        )
    stale = gather_is_stale(row, pin)
    views = await repo.views(row.id)
    parcels = await repo.parcels(row.id)
    current = next((v for v in views if v.kind == "current"), None)
    history = sorted(
        (v for v in views if v.kind == "history" or v is current),
        key=lambda v: (-(v.year or 0), v.label),
    )
    site = None
    if row.status == "succeeded":
        result = check(
            parcels,
            await repo.appraisal_site_sqft(access.study.id),
            tolerance_pct=settings.geo_site_tolerance_pct,
        )
        site = SiteCheckOut.model_validate(
            {
                **{n: getattr(result, n) for n in SiteCheckOut.model_fields},
                "parcels": list(result.parcels),
            }
        )
    walls, rulers = await _building_walls(session, access.study.id, row.id, settings)
    return PublicPropertyOut(
        enabled=settings.public_geo,
        gather=_gather_out(row, pin),
        current=None if current is None else _view_out(current, stale, row.sources),
        history=[_view_out(v, stale, row.sources) for v in history],
        parcels=[_parcel_out(p) for p in parcels],
        site_check=site,
        lidar=_lidar_out(
            row.lidar,
            walls,
            await _photo_walls_inputs(session, access.study.id, access.study.revision)
            if settings.geo_photo_walls and row.lidar
            else None,
            rulers,
        ),
        source_dates=await _source_dates(session, row, list(parcels)),
    )


@writes.post(
    "/studies/{study_id}/property/public",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Gather the property's public records (in the background)",
    description="202 with the queued gather; poll `GET .../property/public`. 200 with the recent "
    "gather when the same pin was gathered within `GEO_RECENT_HOURS` (send `force: true` to "
    "gather again). 409 `geo-off`, 409 `geo-in-progress`, 422 `geo-no-point`, 503 when the "
    "workflow cannot start.",
    responses={200: {"model": GatherOut}, **problems(403, 404, 409, 422, 503)},
)
async def start_gather(
    study_id: StudyIdPath,
    request: Request,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    response: Response,
    body: GatherIn | None = None,
) -> GatherOut:
    settings: Settings = request.app.state.settings
    force = body.force if body is not None else False
    async with session_scope(sessionmaker) as session:
        access = await require_study_access(session, user, study_id, OrgRole.ENGINEER)
        if not settings.public_geo:
            raise Conflict(
                "Public records are turned off on this deployment.",
                type_suffix="geo-off",
                code=E.GEO_OFF,
            )
        repo = PublicGeoRepository(session)
        pin = await repo.pin(access.study.id)
        if pin is None or pin.lat is None or pin.lon is None:
            raise Unprocessable(
                "Drop the pin on the house first (PUT .../property/pin with lat and lon); public "
                "records are looked up by point.",
                type_suffix="geo-no-point",
                code=E.GEO_NO_POINT,
            )
        if not force and settings.geo_recent_hours > 0:
            since = datetime.now(UTC) - timedelta(hours=settings.geo_recent_hours)
            recent = next(
                (
                    row
                    for row in await repo.recent_successes(access.study.id, since=since)
                    if not gather_is_stale(row, pin)
                ),
                None,
            )
            if recent is not None:
                response.status_code = status.HTTP_200_OK
                return _gather_out(recent, pin)
        try:
            row = await repo.create_gather(access.study.id, user_id=user.id, pin=pin)
        except GeoActiveError as exc:
            raise Conflict(
                f"Public records for this property are already being gathered ({exc.gather_id}).",
                type_suffix="geo-in-progress",
                code=E.GEO_IN_PROGRESS,
            ) from exc
        gather_id = row.id
    starter: GeoStarter | None = getattr(request.app.state, "geo_starter", None)
    try:
        if starter is None:
            raise GeoStartError("no workflow service")
        await starter.start(str(gather_id))
    except GeoStartError as exc:
        async with session_scope(sessionmaker) as session:
            await PublicGeoRepository(session).mark_unstarted(gather_id, code=E.GEO_UNAVAILABLE)
        logger.warning(
            "public geo start failed",
            extra={"error_code": E.GEO_UNAVAILABLE, "gather_id": str(gather_id)},
        )
        raise ServiceUnavailable(
            "Public records could not start; try again in a minute.",
            retry_after=30,
            code=E.GEO_UNAVAILABLE,
        ) from exc
    logger.info("public geo queued", extra={"study_id": str(study_id), "gather_id": str(gather_id)})
    async with session_scope(sessionmaker) as session:
        repo = PublicGeoRepository(session)
        queued = await repo.gather(study_id, gather_id)
        assert queued is not None
        return _gather_out(queued, await repo.pin(study_id))


@reads.get(
    "/studies/{study_id}/property/public/views/{view_id}/image",
    summary="One public view's image",
    description="`ETag` is the image's sha256; `If-None-Match` with it answers 304.",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {}, "image/png": {}}},
        304: {"description": "Not modified."},
        **problems(404),
    },
)
async def get_public_image(
    access: ViewerStudy,
    view_id: ViewIdPath,
    session: SessionDep,
    storage: Annotated[Storage, Depends(get_storage)],
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    view = await PublicGeoRepository(session).view(access.study.id, view_id)
    if view is None:
        raise NotFound("No such public view of this study.")
    etag = f'"{view.sha256}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=3600"}
    if if_none_match is not None and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    try:
        data = await storage.read(view.uri)
    except ObjectNotFound as exc:
        raise NotFound("The image is no longer stored (the study's files were purged).") from exc
    return Response(content=data, media_type=view.content_type, headers=headers)


@ops_reads.get(
    "/ops/geo-incidents",
    summary="Public-source failures, grouped by code and source (operators)",
    description="One row per `BASIS-GEO-<nnn>` and source: count, first and last seen, and the "
    "newest occurrence's study, gather, request and HTTP status. Platform operators only.",
    dependencies=[Depends(require_operator)],
    responses=problems(401, 403),
)
async def list_geo_incidents(session: SessionDep) -> GeoIncidentListOut:
    rows = await PublicGeoRepository(session).incidents()
    return GeoIncidentListOut(
        items=[
            GeoIncidentOut.model_validate(
                {
                    **{n: getattr(r, n) for n in GeoIncidentOut.model_fields if hasattr(r, n)},
                    "what": BY_CODE[r.code].what if r.code in BY_CODE else "",
                }
            )
            for r in rows
        ]
    )


__all__ = ["ops_reads", "reads", "writes"]
