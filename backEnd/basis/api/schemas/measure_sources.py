"""``GET /v1/ops/measure-sources``: which sources each study's outside measurements stand on,
for platform operators (docs/api/MEASURE_SOURCES.md, EVAL_REPORT 161)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from basis.api.schemas.common import ResponseModel
from basis.api.schemas.public_geo import CapturedOut
from basis.db.enums import StudyStatus


class MeasurePinOut(ResponseModel):
    """The study's pin, without its address or its point."""

    placed: bool = Field(description="The pin has a point (not an address alone).")
    confirmed: bool = Field(description="The engineer confirmed it is on the building.")
    check: str | None = Field(
        description="The typed-address check of the search's point (`CAPTURE_PIN_CHECK`): "
        "`on_building`, `moved`, `refused` or `unchecked`; null when nothing checked this "
        "point (the engineer placed it, or the check is off)."
    )
    check_code: str | None = Field(description="The check's `BASIS-GEO-<nnn>`, when it has one.")


class MeasureLidarOut(ResponseModel):
    """What the newest gather says about the lidar (`basis.geo.trace.lidar_trace`): the same
    member the `geo.completed` timeline event carries."""

    outcome: Literal["used", "none", "failed", "off"] = Field(
        description="`used`: a lidar record was stored. `none`: every source asked has no "
        "lidar at the point. `failed`: a source could not be read and none after it gave "
        "lidar. `off`: the gather did not ask (`GEO_LIDAR` off)."
    )
    source: str | None = Field(
        description="The lidar source's id: the federal index (`us-3dep-lidar`), or the second "
        "(`us-noaa-digital-coast-lidar`) or third (`us-usgs-3dep-lidar-tiles`) source read "
        "where the ones before it had none. With `none`, the last source asked; with `failed`, "
        "the source that failed. Null for `off`."
    )
    project: str | None = Field(description="The survey's name, with `used`.")
    year: int | None = Field(description="The survey's year, with `used` and where it is known.")
    code: str | None = Field(
        description="With `none` or `failed`, why (`BASIS-GEO-<nnn>`). With `used`, the "
        "summary's own code (no building near the pin, or a building at the edge of the area "
        "read), else null."
    )
    shell: Literal["drafted", "refused", "unread", "off"] | None = Field(
        description="With `used`, the building shell beside the lidar: `drafted`, `refused` "
        "(a part was refused: `shell_code`), `unread` (its points could not be read) or `off` "
        "(`GEO_SHELL` off). Null otherwise."
    )
    shell_code: str | None = Field(
        description="The first part the shell refused, or why it could not be read."
    )
    footprint_on_record: bool | None = Field(
        description="Whether the building footprint on record was found at the pin "
        "(`GEO_STRUCTURE`); null when the gather did not ask."
    )
    captured: CapturedOut | None = Field(
        default=None,
        description="With `used`, when the survey was flown, as the gather stored it "
        "(`GEO_SOURCE_DATES`, EVAL_REPORT 178); null for a gather made without it.",
    )
    settings: dict[str, Any] | None = Field(
        description="The lidar settings the gather ran under, by setting name, as stored with "
        "its lidar record. Null for a gather made before they were stored, and for a gather "
        "with no lidar record (its `geo.completed` timeline event carries them)."
    )


class MeasureGatherOut(ResponseModel):
    id: uuid.UUID
    status: Literal["queued", "running", "succeeded", "failed"]
    code: str | None
    requested_at: datetime
    finished_at: datetime | None
    stale: bool = Field(
        description="Gathered at another point than the pin's current one (more than 1 m away)."
    )
    lidar: MeasureLidarOut | None = Field(description="Null until the gather has succeeded.")


class MeasureReasonOut(ResponseModel):
    reason: str = Field(description="`takeoff.inputs.draft_not_used`, as written on the rows.")
    code: str | None = Field(description="`takeoff.inputs.draft_not_used_code`.")
    rows: int


class MeasureExteriorOut(ResponseModel):
    """The roof, siding and gutter rows of the study's current revision. A second row of a
    quantity measured once (quantity 0) is not counted."""

    rows: int
    from_lidar_draft: int = Field(
        description="Rows whose inputs keep a draft drawn from the lidar shell: still "
        "unverified, verified, or replaced by the engineer's own measurement."
    )
    from_earth_draft: int = Field(
        default=0,
        description="Rows whose inputs keep a draft drawn from the aerial 3D surface where "
        "there was no lidar (`MEASURE_DRAFTS_EARTH`, EVAL_REPORT 176), counted the same way.",
    )
    drafts_unverified: int = Field(
        description="Of the drafted rows (lidar and aerial surface), the ones nobody has verified."
    )
    not_drafted: int = Field(
        description="Rows the lidar did not draft (`MEASURE_DRAFTS_EXTERIOR` on): they keep "
        "the appraisal's formula, with the reason."
    )
    reasons: list[MeasureReasonOut] = Field(description="Why, most rows first.")


class MeasureSourceOut(ResponseModel):
    study_id: uuid.UUID
    property_name: str
    status: StudyStatus
    revision: int = Field(description="The study's current revision: the rows counted.")
    created_at: datetime
    org_id: uuid.UUID
    firm_name: str | None
    pin: MeasurePinOut | None = Field(description="Null when the study has no pin.")
    gathers: int = Field(description="How many gathers of the public records the study has.")
    gather: MeasureGatherOut | None = Field(
        description="The newest gather, whatever its status (as `GET .../property/public` "
        "shows it). The drafts stand on the newest succeeded gather that asked for the lidar, "
        "which is this one unless it has not succeeded or did not ask."
    )
    captures: int = Field(description="Property captures of the study, any status.")
    captures_succeeded: int
    saved_street_views: int
    exterior: MeasureExteriorOut


class MeasureSourcePageOut(ResponseModel):
    items: list[MeasureSourceOut]
    next_cursor: str | None = Field(description="Continues with older studies; null on the last.")
