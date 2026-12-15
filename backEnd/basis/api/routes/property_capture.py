"""Property pictures: the pin and the captures of a study's property
(docs/api/PROPERTY_CAPTURE.md, EVAL_REPORT 98).

* ``GET /v1/studies/{id}/property`` (viewer): the pin (``ETag`` its version, ``"0"`` while
  none), the newest capture with its views, and whether captures are on.
* ``PUT /v1/studies/{id}/property/pin`` (engineer, ``If-Match``): the address, the point and
  the engineer's confirmation that the point is on the right house.
* ``POST /v1/studies/{id}/property/captures`` (engineer): queue a capture. 409
  ``capture-off`` while ``PROPERTY_CAPTURE`` is off, 422 ``capture-no-address`` without a pin,
  409 ``capture-in-progress`` while one is queued, waiting or running, 200 with the recent
  capture when the same pin was captured within ``CAPTURE_RECENT_HOURS`` (unless ``force``),
  else 202. The row is committed first, then the workflow started (the study start's order);
  when the start fails the row is marked failed (``E.CAPTURE_UNAVAILABLE``) and the answer is
  503. A pause (breaker, caps) is not a refusal: the capture is accepted and waits.
* ``GET .../property/captures`` and ``.../captures/{capture_id}`` (viewer).
* ``GET .../property/views/{view_id}/image`` (viewer): the PNG, ``ETag`` its sha256.
* ``GET/POST .../property/street-views`` (viewer/engineer) and ``DELETE
  .../property/street-views/{view_id}`` (engineer): the views the engineer saved from the
  street-level viewer on the Property page (EVAL_REPORT 126). Only the panorama's id and the
  engineer's direction and note are kept; the page shows the view live.
* ``GET /v1/ops/capture-incidents`` (operators): the grouped failures, newest first.
"""

from __future__ import annotations

import logging
import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final

from fastapi import Depends, Header, Path, Query, Request, Response, status

from basis.api.errors import (
    Conflict,
    NotFound,
    PreconditionFailed,
    ServiceUnavailable,
    Unprocessable,
)
from basis.api.operators import require_operator
from basis.api.preconditions import ETAG_HEADER, intake_etag, parse_if_match
from basis.api.routes.common import get_storage, problems, read_router, write_router
from basis.api.routes.report import IfMatchHeader
from basis.api.schemas.property import (
    CaptureIn,
    CaptureListOut,
    CaptureOut,
    IncidentListOut,
    IncidentOut,
    PinIn,
    PinOut,
    PropertyOut,
    StreetViewIn,
    StreetViewListOut,
    StreetViewOut,
    ViewOut,
)
from basis.api.users import (
    CurrentUserDep,
    SessionmakerDep,
    StudyIdPath,
    require_study_access,
    study_access,
)
from basis.capture import messages
from basis.capture.leaf import Dated, measure_on
from basis.capture.starter import CaptureStarter, CaptureStartError
from basis.capture.street import contributed
from basis.config import Settings
from basis.db.enums import OrgRole
from basis.db.errors import PreconditionFailedError
from basis.db.models import CaptureView, PropertyCapture, PropertyPin, SavedStreetView
from basis.db.repositories import VisibleStudy
from basis.db.repositories.property import (
    CaptureActiveError,
    PinDocument,
    PropertyRepository,
    StreetViewDocument,
    StreetViewLimitError,
)
from basis.db.session import SessionDep, session_scope
from basis.errors.catalogue import BY_CODE
from basis.errors.codes import E
from basis.storage import ObjectNotFound, Storage

logger = logging.getLogger(__name__)

reads = read_router(tags=["property"])
writes = write_router(tags=["property"])
ops_reads = read_router(tags=["ops"])

ViewerStudy = Annotated[VisibleStudy, Depends(study_access(OrgRole.VIEWER))]
EngineerStudy = Annotated[VisibleStudy, Depends(study_access(OrgRole.ENGINEER))]
CaptureIdPath = Annotated[uuid.UUID, Path(description="Capture id.")]
ViewIdPath = Annotated[uuid.UUID, Path(description="View id.")]
StreetViewIdPath = Annotated[uuid.UUID, Path(description="Saved street view id.")]
PNG: Final = "image/png"


def _pin_out(pin: PropertyPin | None) -> PinOut | None:
    return None if pin is None else PinOut.model_validate(pin)


def message_for(row: PropertyCapture) -> str:
    if row.status == "queued":
        return messages.QUEUED
    if row.status == "running":
        return messages.RUNNING
    if row.status == "succeeded":
        return messages.COMPLETED
    if row.status == "waiting":
        return messages.WAITING_TURN if row.code is None else messages.PAUSED
    return row.reason or messages.failed(row.code or "")


# A view is of the current pin while the pin's point is where the view was taken: confirming
# the pin or editing its address does not move the point and so does not call for new views.
SAME_POINT_M: Final = 1.0


def same_point(lat1: float, lon1: float, lat2: float, lon2: float) -> bool:
    """Within :data:`SAME_POINT_M` on the ground (an equirectangular distance is exact
    enough at a metre)."""
    north = math.radians(lat2 - lat1) * 6_371_008.8
    east = math.radians(lon2 - lon1) * 6_371_008.8 * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(north, east) <= SAME_POINT_M


def view_is_stale(view: CaptureView, pin: PropertyPin | None) -> bool:
    if pin is None:
        return False
    if pin.lat is None or pin.lon is None:
        return True
    return not same_point(view.lat, view.lon, pin.lat, pin.lon)


def _view_out(view: CaptureView, pin: PropertyPin | None) -> ViewOut:
    return ViewOut.model_validate(
        {
            **{name: getattr(view, name) for name in ViewOut.model_fields if hasattr(view, name)},
            "stale": view_is_stale(view, pin),
        }
    )


async def _capture_out(
    repo: PropertyRepository, row: PropertyCapture, pin: PropertyPin | None
) -> CaptureOut:
    views = await repo.views(row.id)
    choice = measure_on(
        [
            Dated(str(v.id), v.imagery_on, v.leaf or "unknown", v.pixel_size_m)  # type: ignore[arg-type]
            for v in views
        ]
    )
    return CaptureOut(
        id=row.id,
        status=row.status,  # type: ignore[arg-type]
        code=row.code,
        message=message_for(row),
        resume_at=row.resume_at if row.status == "waiting" else None,
        requested_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        pin_version=row.pin_version,
        views=[_view_out(v, pin) for v in views],
        notes=list(row.notes or []),
        measure_on=None if choice is None else uuid.UUID(choice),
    )


@reads.get(
    "/studies/{study_id}/property",
    summary="The property's pin and its newest pictures",
    description='The pin (`ETag` its version; `"0"` and `pin: null` while none), the newest '
    "capture with its views, and whether this deployment takes captures.",
)
async def get_property(
    access: ViewerStudy, session: SessionDep, request: Request, response: Response
) -> PropertyOut:
    settings: Settings = request.app.state.settings
    repo = PropertyRepository(session)
    pin = await repo.pin(access.study.id)
    newest = await repo.captures(access.study.id, limit=1)
    response.headers[ETAG_HEADER] = intake_etag(pin.version if pin else 0)
    return PropertyOut(
        pin=_pin_out(pin),
        capture=await _capture_out(repo, newest[0], pin) if newest else None,
        enabled=settings.property_capture,
    )


@writes.put(
    "/studies/{study_id}/property/pin",
    summary="Set the property's address, point and confirmation",
    description="The whole pin. A point you send that differs from the stored one is yours "
    "(`source: engineer`); no point clears it, and the next capture searches the address. "
    "`confirmed` needs a point; moving the point withdraws an earlier confirmation unless "
    "this request confirms it. Views taken at another point than the pin's current one are "
    "marked `stale`; confirming or editing the address without moving the point keeps them "
    "current. "
    f"`If-Match` with the `ETag` of the `GET` (412 {E.CAPTURE_PIN_PRECONDITION_FAILED} with "
    "the current `ETag` otherwise; `*` only over a saved pin).",
    responses=problems(403, 404, 412),
)
async def put_pin(
    body: PinIn,
    access: EngineerStudy,
    user: CurrentUserDep,
    session: SessionDep,
    response: Response,
    if_match: IfMatchHeader = None,
) -> PinOut:
    condition = parse_if_match(if_match)
    try:
        written = await PropertyRepository(session).write_pin(
            access.study.id,
            PinDocument(body.address, body.lat, body.lon, body.confirmed),
            user_id=user.id,
            precondition=None if condition is None else condition.allows,
        )
    except PreconditionFailedError as exc:
        current = intake_etag(exc.version)
        raise PreconditionFailed(
            f"The pin changed since you read it (its ETag is now {current}); nothing was "
            "written. Read it again, reapply your change, and send the new ETag.",
            headers={ETAG_HEADER: current},
            code=E.CAPTURE_PIN_PRECONDITION_FAILED,
        ) from exc
    logger.info(
        "property pin set",
        extra={
            "study_id": str(access.study.id),
            "version_before": written.version_before,
            "version_after": written.row.version,
            "changed": written.changed,
        },
    )
    response.headers[ETAG_HEADER] = intake_etag(written.row.version)
    out = _pin_out(written.row)
    assert out is not None
    return out


@writes.post(
    "/studies/{study_id}/property/captures",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Take pictures of the property (in the background)",
    description="202 with the queued capture. It runs on the capture worker and may pause "
    "(`status: waiting`, `resume_at`) and resume on its own; poll `GET .../property`. "
    "200 with the recent capture when the same pin was captured within "
    "`CAPTURE_RECENT_HOURS` (send `force: true` to take them again). 409 `capture-off`, 409 "
    "`capture-in-progress`, 422 `capture-no-address`, 503 when the workflow cannot start.",
    responses={200: {"model": CaptureOut}, **problems(403, 404, 409, 422, 503)},
)
async def start_capture(
    study_id: StudyIdPath,
    request: Request,
    user: CurrentUserDep,
    sessionmaker: SessionmakerDep,
    response: Response,
    body: CaptureIn | None = None,
) -> CaptureOut:
    settings: Settings = request.app.state.settings
    force = body.force if body is not None else False
    async with session_scope(sessionmaker) as session:
        access = await require_study_access(session, user, study_id, OrgRole.ENGINEER)
        if not settings.property_capture:
            raise Conflict(
                "Property pictures are turned off on this deployment.",
                type_suffix="capture-off",
                code=E.CAPTURE_OFF,
            )
        repo = PropertyRepository(session)
        pin = await repo.pin(access.study.id)
        if pin is None:
            raise Unprocessable(
                "Set the property's address or drop its pin first (PUT .../property/pin).",
                type_suffix="capture-no-address",
                code=E.CAPTURE_NO_ADDRESS,
            )
        if not force and settings.capture_recent_hours > 0:
            since = datetime.now(UTC) - timedelta(hours=settings.capture_recent_hours)
            # Reused when its views were taken at the pin's current point (a confirmation or
            # an address edit does not move the point, so it does not spend a new capture).
            if pin.lat is not None:
                for recent in await repo.recent_successes(access.study.id, since=since):
                    views = await repo.views(recent.id)
                    if views and not view_is_stale(views[0], pin):
                        response.status_code = status.HTTP_200_OK
                        return await _capture_out(repo, recent, pin)
        try:
            row = await repo.create_capture(
                access.study.id, user_id=user.id, pin_version=pin.version
            )
        except CaptureActiveError as exc:
            raise Conflict(
                f"A capture of this property is already in progress ({exc.capture_id}).",
                type_suffix="capture-in-progress",
                code=E.CAPTURE_IN_PROGRESS,
            ) from exc
        capture_id = row.id
    starter: CaptureStarter | None = getattr(request.app.state, "capture_starter", None)
    try:
        if starter is None:
            raise CaptureStartError("no workflow service")
        await starter.start(str(capture_id))
    except CaptureStartError as exc:
        async with session_scope(sessionmaker) as session:
            await PropertyRepository(session).mark_unstarted(
                capture_id,
                code=E.CAPTURE_UNAVAILABLE,
                reason=messages.failed(E.CAPTURE_UNAVAILABLE),
            )
        logger.warning(
            "capture start failed",
            extra={"error_code": E.CAPTURE_UNAVAILABLE, "capture_id": str(capture_id)},
        )
        raise ServiceUnavailable(
            "Property pictures could not start; try again in a minute.",
            retry_after=30,
            code=E.CAPTURE_UNAVAILABLE,
        ) from exc
    logger.info("capture queued", extra={"study_id": str(study_id), "capture_id": str(capture_id)})
    async with session_scope(sessionmaker) as session:
        repo = PropertyRepository(session)
        queued = await repo.capture(study_id, capture_id)
        assert queued is not None
        return await _capture_out(repo, queued, await repo.pin(study_id))


@reads.get(
    "/studies/{study_id}/property/captures",
    summary="The property's captures, newest first",
    responses=problems(404),
)
async def list_captures(
    access: ViewerStudy,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> CaptureListOut:
    repo = PropertyRepository(session)
    pin = await repo.pin(access.study.id)
    rows = await repo.captures(access.study.id, limit=limit)
    return CaptureListOut(items=[await _capture_out(repo, row, pin) for row in rows])


@reads.get(
    "/studies/{study_id}/property/captures/{capture_id}",
    summary="One capture with its views",
    responses=problems(404),
)
async def get_capture(
    access: ViewerStudy, capture_id: CaptureIdPath, session: SessionDep
) -> CaptureOut:
    repo = PropertyRepository(session)
    row = await repo.capture(access.study.id, capture_id)
    if row is None:
        raise NotFound("No such capture of this study.")
    return await _capture_out(repo, row, await repo.pin(access.study.id))


@reads.get(
    "/studies/{study_id}/property/views/{view_id}/image",
    summary="One view's image (PNG)",
    description="`ETag` is the image's sha256; `If-None-Match` with it answers 304.",
    response_class=Response,
    responses={200: {"content": {PNG: {}}}, 304: {"description": "Not modified."}, **problems(404)},
)
async def get_view_image(
    access: ViewerStudy,
    view_id: ViewIdPath,
    session: SessionDep,
    storage: Annotated[Storage, Depends(get_storage)],
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    view = await PropertyRepository(session).view(access.study.id, view_id)
    if view is None:
        raise NotFound("No such view of this study.")
    etag = f'"{view.sha256}"'
    headers = {ETAG_HEADER: etag, "Cache-Control": "private, max-age=3600"}
    if if_none_match is not None and etag in [t.strip() for t in if_none_match.split(",")]:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    try:
        data = await storage.read(view.uri)
    except ObjectNotFound as exc:
        raise NotFound(
            "The view's image is no longer stored (the study's files were purged)."
        ) from exc
    return Response(content=data, media_type=PNG, headers=headers)


def street_view_on(settings: Settings) -> bool:
    """New views can be saved: the setting is on and the page has a key to load the viewer."""
    return settings.street_view_panel and settings.street_view_browser_key is not None


def _street_view_out(row: SavedStreetView) -> StreetViewOut:
    return StreetViewOut(
        id=row.id,
        pano_id=row.pano_id,
        heading_deg=row.heading_deg,
        pitch_deg=row.pitch_deg,
        zoom=row.zoom,
        note=row.note,
        label=row.label,
        saved_by=row.saved_by,
        saved_at=row.created_at,
    )


async def _street_views_out(
    repo: PropertyRepository, study_id: uuid.UUID, settings: Settings
) -> StreetViewListOut:
    return StreetViewListOut(
        items=[_street_view_out(r) for r in await repo.street_views(study_id)],
        limit=settings.street_view_max_saved,
        enabled=street_view_on(settings),
    )


@reads.get(
    "/studies/{study_id}/property/street-views",
    summary="The street-level views saved for the property, oldest first",
    description="Each is a panorama's id with the engineer's direction and note; the page "
    "shows it live in the street-level viewer. Readable while the viewer is off.",
    responses=problems(404),
)
async def list_street_views(
    access: ViewerStudy, session: SessionDep, request: Request
) -> StreetViewListOut:
    return await _street_views_out(
        PropertyRepository(session), access.study.id, request.app.state.settings
    )


@writes.post(
    "/studies/{study_id}/property/street-views",
    status_code=status.HTTP_201_CREATED,
    summary="Save the street-level view the engineer is looking at",
    description="201 with the saved view. "
    f"409 `street-view-off` ({E.STREET_VIEW_OFF}) while the viewer is off; "
    f"409 `street-view-limit` ({E.STREET_VIEW_LIMIT}) at `STREET_VIEW_MAX_SAVED` views; "
    f"422 `street-view-visitor-photo` ({E.STREET_VIEW_VISITOR_PHOTO}) for a visitor's photo "
    f"sphere; 422 `street-view-label-unknown` ({E.STREET_VIEW_LABEL_UNKNOWN}) for a `label` "
    "no component of the study carries. Records `property.street_view_saved` on the timeline.",
    responses=problems(403, 404, 409, 422),
)
async def save_street_view(
    body: StreetViewIn,
    access: EngineerStudy,
    user: CurrentUserDep,
    session: SessionDep,
    request: Request,
) -> StreetViewOut:
    settings: Settings = request.app.state.settings
    if not street_view_on(settings):
        raise Conflict(
            "The street-level viewer is turned off on this deployment.",
            type_suffix="street-view-off",
            code=E.STREET_VIEW_OFF,
        )
    if contributed(body.pano_id, settings.street_view_visitor_rule):
        raise Unprocessable(
            "This panorama is a visitor's own photo, not street-level imagery; step to a "
            "panorama taken from the street and save that one.",
            type_suffix="street-view-visitor-photo",
            code=E.STREET_VIEW_VISITOR_PHOTO,
        )
    note = body.note.strip() if body.note is not None else None
    repo = PropertyRepository(session)
    if body.label is not None and not await repo.has_component_label(access.study.id, body.label):
        raise Unprocessable(
            "No component of this study has that label; save the view for a row of the study, "
            "or without a label.",
            type_suffix="street-view-label-unknown",
            code=E.STREET_VIEW_LABEL_UNKNOWN,
        )
    try:
        row = await repo.save_street_view(
            access.study.id,
            StreetViewDocument(
                body.pano_id, body.heading_deg, body.pitch_deg, body.zoom, note, body.label
            ),
            user_id=user.id,
            limit=settings.street_view_max_saved,
        )
    except StreetViewLimitError as exc:
        raise Conflict(
            f"This study already has {exc.limit} saved street views; remove one you no longer "
            "need, then save again.",
            type_suffix="street-view-limit",
            code=E.STREET_VIEW_LIMIT,
        ) from exc
    logger.info(
        "street view saved",
        extra={"study_id": str(access.study.id), "street_view_id": str(row.id)},
    )
    return _street_view_out(row)


@writes.delete(
    "/studies/{study_id}/property/street-views/{view_id}",
    summary="Remove a saved street-level view",
    description="Answers the views that remain. Allowed while the viewer is off. Records "
    "`property.street_view_removed` on the timeline (`before` the removed view).",
    responses=problems(403, 404),
)
async def remove_street_view(
    access: EngineerStudy,
    view_id: StreetViewIdPath,
    user: CurrentUserDep,
    session: SessionDep,
    request: Request,
) -> StreetViewListOut:
    repo = PropertyRepository(session)
    if not await repo.remove_street_view(access.study.id, view_id, user_id=user.id):
        raise NotFound("No such saved street view of this study.")
    logger.info(
        "street view removed",
        extra={"study_id": str(access.study.id), "street_view_id": str(view_id)},
    )
    return await _street_views_out(repo, access.study.id, request.app.state.settings)


@ops_reads.get(
    "/ops/capture-incidents",
    summary="Property-capture failures, grouped by code (operators)",
    description="One row per `BASIS-CAPTURE-<nnn>` seen: count, first and last seen, and the "
    "newest occurrence's study, capture, page, HTTP status and evidence prefix. Platform "
    "operators only (`OPS_OPERATOR_UIDS`).",
    dependencies=[Depends(require_operator)],
    responses=problems(401, 403),
)
async def list_capture_incidents(session: SessionDep) -> IncidentListOut:
    rows = await PropertyRepository(session).incidents()
    return IncidentListOut(
        items=[
            IncidentOut.model_validate(
                {
                    **{n: getattr(r, n) for n in IncidentOut.model_fields if hasattr(r, n)},
                    "what": BY_CODE[r.code].what if r.code in BY_CODE else "",
                }
            )
            for r in rows
        ]
    )


__all__ = ["ops_reads", "reads", "writes"]
