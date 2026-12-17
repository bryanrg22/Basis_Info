"""``GET /v1/ops/measure-sources``: which sources each study's outside measurements stand on,
one row a study, newest first, across firms (docs/api/MEASURE_SOURCES.md, EVAL_REPORT 161).

For the platform operators' question "which houses used the lidar, which did not, and why":
per study the pin (placed, confirmed, the typed-address check), the newest gather of the
public records and its lidar outcome, the counts of captures and saved street views, and how
many of the roof, siding and gutter rows stand on a lidar draft or fell back to the formula,
with the reasons. Read from the tables as they are; nothing is stored, and no file is opened.

Operators only (``OPS_OPERATOR_UIDS``, :func:`~basis.api.operators.require_operator`); a firm
role, owner included, never grants it. The row names the study and its firm as the other
operator routes do (``GET /v1/ops/studies/{id}/documents``) and carries no address, owner or
coordinate: the pin and the gather are reported by what they are, never by where.
"""

from __future__ import annotations

import logging
import uuid
from typing import Annotated

from fastapi import Depends, Query

from basis.api.errors import Unprocessable
from basis.api.operators import require_operator
from basis.api.routes.common import problems, read_router
from basis.api.schemas.measure_sources import (
    MeasureExteriorOut,
    MeasureGatherOut,
    MeasureLidarOut,
    MeasurePinOut,
    MeasureReasonOut,
    MeasureSourceOut,
    MeasureSourcePageOut,
)
from basis.db.repositories.measure_sources import (
    DEFAULT_MEASURE_SOURCE_PAGE,
    MAX_MEASURE_SOURCE_PAGE,
    MeasureSource,
    MeasureSourceRepository,
)
from basis.db.session import SessionDep
from basis.errors.codes import E

MAX_CURSOR_LENGTH = 80

logger = logging.getLogger(__name__)

reads = read_router(tags=["ops"])


def _out(row: MeasureSource) -> MeasureSourceOut:
    gather = row.gather
    return MeasureSourceOut(
        study_id=row.study.id,
        property_name=row.study.property_name,
        status=row.study.status,
        revision=row.study.revision,
        created_at=row.study.created_at,
        org_id=row.study.org_id,
        firm_name=row.firm_name,
        pin=None if row.pin is None else MeasurePinOut.model_validate(row.pin),
        gathers=row.gathers,
        gather=None
        if gather is None
        else MeasureGatherOut(
            id=gather.id,
            status=gather.status,  # type: ignore[arg-type]  # the table's check is the Literal
            code=gather.code,
            requested_at=gather.requested_at,
            finished_at=gather.finished_at,
            stale=gather.stale,
            lidar=None if gather.lidar is None else MeasureLidarOut.model_validate(gather.lidar),
        ),
        captures=row.captures,
        captures_succeeded=row.captures_succeeded,
        saved_street_views=row.saved_street_views,
        exterior=MeasureExteriorOut(
            rows=row.exterior.rows,
            from_lidar_draft=row.exterior.from_lidar_draft,
            from_earth_draft=row.exterior.from_earth_draft,
            drafts_unverified=row.exterior.drafts_unverified,
            not_drafted=row.exterior.not_drafted,
            reasons=[MeasureReasonOut.model_validate(r) for r in row.exterior.reasons],
        ),
    )


@reads.get(
    "/ops/measure-sources",
    summary="Which sources each study's outside measurements stand on (platform operators)",
    description="One row a study, newest first, any firm (`org_id` keeps one firm's): the pin "
    "(placed, confirmed, the typed-address check), the newest gather of the public records "
    "with its lidar outcome (used, none at the address, failed or not asked; the source, the "
    "survey and its year; the building shell and the first part it refused; whether the "
    "footprint on record was found), the counts of property captures and saved street views, "
    "and of the current revision's roof, siding and gutter rows how many stand on a lidar "
    "draft and how many kept the formula, with the reasons. No address, owner or coordinate. "
    "`next_cursor` continues with older studies. Operators only (`OPS_OPERATOR_UIDS`); a firm "
    "role never grants it (docs/api/MEASURE_SOURCES.md).",
    dependencies=[Depends(require_operator)],
    responses=problems(403),
)
async def list_measure_sources(
    session: SessionDep,
    limit: Annotated[
        int, Query(ge=1, le=MAX_MEASURE_SOURCE_PAGE, description="Studies per page.")
    ] = DEFAULT_MEASURE_SOURCE_PAGE,
    cursor: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=MAX_CURSOR_LENGTH,
            description="Opaque `next_cursor` of the previous page.",
        ),
    ] = None,
    org_id: Annotated[uuid.UUID | None, Query(description="Only this firm's studies.")] = None,
) -> MeasureSourcePageOut:
    try:
        page = await MeasureSourceRepository(session).page(
            org_id=org_id, cursor=cursor, limit=limit
        )
    except ValueError:
        raise Unprocessable(
            "invalid pagination cursor", type_suffix="invalid-cursor", code=E.API_INVALID_CURSOR
        ) from None
    logger.info(
        "operator listed measure sources",
        extra={"studies": len(page.items), "org_id": None if org_id is None else str(org_id)},
    )
    return MeasureSourcePageOut(
        items=[_out(row) for row in page.items], next_cursor=page.next_cursor
    )


__all__ = ["reads"]
