"""Public geographic sources of a study's property (docs/api/PUBLIC_GEO.md)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field

from basis.api.schemas.common import RequestModel, ResponseModel
from basis.errors.codes import E


class CapturedOut(ResponseModel):
    """When one outside source was captured (`GEO_SOURCE_DATES`, EVAL_REPORT 178): as precisely
    as the source allows, and how it was known. Never guessed: what cannot be known is
    `unknown` with the reason in `note`."""

    source: str = Field(description="The source's id (`us-3dep-lidar`, a registry entry, ...).")
    what: str = Field(
        description="What was captured, in words: `lidar survey`, `overhead picture`, "
        "`footprint on record`, `Google Earth imagery`, `parcel record`."
    )
    start: date | None = Field(description="The first day; null when unknown.")
    end: date | None = Field(description="The last day (`start` for one day); null when unknown.")
    precision: Literal["day", "range", "year", "unknown"] = Field(
        description="`day`: one day. `range`: from `start` to `end` (a survey flown over weeks, "
        "the days the points over the house were flown). `year`: only the year is known "
        "(`start` January 1, `end` December 31). `unknown`."
    )
    how: Literal["data", "published", "name", "unknown"] = Field(
        description="How it was known: `data`, read from the data itself (the GPS time of the "
        "lidar points over the building); `published`, the source's own metadata for the place "
        "(the 3DEP work unit's collection dates, NOAA's catalogue, the image catalogue's "
        "acquisition date, the footprint layer's picture date, the viewer's status bar); "
        "`name`, a year in the survey's name; `unknown`."
    )
    note: str = Field(description="How it was known, or why it is not, in words.")


class LidarDatesOut(ResponseModel):
    """Every way the lidar survey's date was known, beside the one `captured` shows."""

    points: CapturedOut | None = Field(
        description="The days the points over the building (else the area read) were flown, "
        "from their GPS time."
    )
    published: CapturedOut | None = Field(
        description="The survey's published collection window: the federal index's 3DEP work "
        "unit (WESM `collect_start` to `collect_end`), NOAA's catalogue or the USGS work unit "
        "read. Null where the source publishes none Basis reads."
    )
    name: CapturedOut | None = Field(description="The year in the survey's name.")
    work_unit: str | None = Field(description="The 3DEP work unit matched, where one was.")
    disagrees: str | None = Field(
        description="Where these disagree, in words (the days flown outside the published "
        "window, the name's year not the year flown); null when they agree."
    )


class SourceDatesOut(ResponseModel):
    """When each source the property's outside measurements stand on was captured, side by
    side (EVAL_REPORT 178): the lidar, the current overhead picture, the footprint on record,
    the parcel and the newest Google Earth capture."""

    sources: list[CapturedOut]
    spread: str | None = Field(
        description="Where the known dates fall in different years, in words (`captured 6 years "
        "apart (lidar survey 2017, footprint on record 2023)...`): a building changed between "
        "them would make the sources disagree. Null when they share a year or fewer than two "
        "are known."
    )


class PublicViewOut(ResponseModel):
    id: uuid.UUID
    kind: Literal["current", "history"] = Field(
        description="`current`: the best public image at the point (pixel size, then leaf-off, "
        "then recency); `history`: one per year."
    )
    label: str
    source_id: str = Field(description="The registry entry (basis/geo/sources.json).")
    year: int | None = Field(description="The imagery's year (read at the point for mosaics).")
    year_label: str | None = Field(
        description="When the source mixes years, e.g. `2018-2024 by county`."
    )
    leaf_off: bool | None = Field(description="As the source states it; null when not stated.")
    lat: float = Field(description="The view's centre (the pin it was taken around).")
    lon: float
    pixel_size_m: float = Field(
        description="Ground metres per pixel at the centre, north up (Web Mercator is conformal: "
        "square on the ground). Convert a traced pixel like a property view: east = (x - width / "
        "2) * s, north = (height / 2 - y) * s."
    )
    native_pixel_m: float | None = Field(description="The source's own pixel size.")
    crs: str = Field(description="`EPSG:3857`.")
    bbox: list[float] = Field(
        description="`[xmin, ymin, xmax, ymax]` in EPSG:3857 metres: the exact georeference."
    )
    bbox_lonlat: list[float] = Field(description="`[west, south, east, north]`.")
    width: int
    height: int
    content_type: str
    sha256: str
    credit: str = Field(description="The credit line to show and print with the image.")
    terms_class: Literal["public-domain", "open-with-credit", "no-terms-stated", "restricted"]
    terms_url: str = Field(description="Where the terms were read.")
    captured_at: datetime
    stale: bool = Field(
        description="Taken around another point than the pin's current one (more than 1 m away); "
        "confirming the pin or editing its address does not make a view stale."
    )
    taken: CapturedOut | None = Field(
        default=None,
        description="When the picture was taken (`GEO_SOURCE_DATES`): the current view's from "
        "its image catalogue where the source has one, else the year the source gives; a "
        "history view's year. Null for a gather made without it.",
    )


class ParcelOut(ResponseModel):
    parcel_id: str | None
    source_id: str
    under_pin: bool = Field(description="False: one of the same owner's adjacent parcels.")
    owner: str | None
    address: str | None
    area_sqft: float = Field(description="The polygon's area on the WGS84 ellipsoid.")
    area_acres: float
    layer_acres: float | None = Field(description="The layer's own acres (assessor or deed).")
    land_value: float | None
    improvement_value: float | None
    total_value: float | None
    year_built: int | None
    building_area_sqft: float | None
    stories: float | None
    geometry: dict[str, Any] = Field(description="GeoJSON polygon, lon/lat.")
    credit: str
    terms_class: str


class SiteCheckOut(ResponseModel):
    status: Literal["agree", "adjacent_match", "disagree", "no_appraisal", "no_parcel"]
    flag: bool = Field(description="True only for `disagree`: show it as a review flag.")
    code: str | None = Field(
        description=f"`{E.GEO_SITE_AREA_MISMATCH}` (disagree) or "
        f"`{E.GEO_SITE_AREA_ADJACENT}` (adjacent)."
    )
    message: str
    appraisal_sqft: float | None = Field(description="The appraisal's `site.area_sqft`.")
    parcel_sqft: float | None = Field(description="The pin's parcel figure compared.")
    layer_sqft: float | None
    polygon_sqft: float | None
    difference_pct: float | None = Field(description="(parcel - appraisal) / appraisal.")
    parcels: list[str | None] = Field(description="The parcel ids in the set that was compared.")
    combined_sqft: float | None
    tolerance_pct: float


class LidarBuildingOut(ResponseModel):
    footprint_m2: float = Field(description="The roof's outline as flown (overhangs included).")
    footprint_sqft: float
    peak_m: float = Field(description="Roof peak above the ground around it (99th percentile).")
    max_m: float = Field(description="The highest building point (a chimney reads here).")
    eave_m: float = Field(
        description="The roof's lowest points above the ground (5th percentile): the eaves."
    )
    ground_elevation_m: float
    points: int
    distance_m: float = Field(description="0 when the pin is on the building.")
    reaches_box_edge: bool = Field(
        default=False,
        description="The building comes within 1 m of the edge of the area read: the footprint "
        "may be cut, or be a block of attached roofs. Merges well inside the area are not "
        "flagged.",
    )
    outline: list[list[float]] = Field(
        default_factory=list,
        description="The roof outline from the lidar, including the overhangs; not the walls. "
        "`[longitude, latitude]` corners counter-clockwise, the first not repeated at the end, "
        "simplified to about one 0.5 m cell's diagonal (EVAL_REPORT 104.2). Empty for a gather "
        "made before the outline was kept.",
    )


class PhotoGroupOut(ResponseModel):
    """An outside photo group of the study's current revision whose name says which side it
    shows (`GEO_PHOTO_WALLS`, EVAL_REPORT 180)."""

    room_id: uuid.UUID
    name: str = Field(description="The group's name as the room step or the engineer gave it.")
    word: str = Field(
        description="The side word read in the name: `front`, `left`, `right`, `rear` (the "
        "viewer's, standing in front of the house and facing it) or a compass side."
    )
    tied_by: Literal["compass word", "street side"] = Field(
        description="`compass word`: the name says the compass side itself. `street side`: a "
        "relative word turned into a compass side from the side facing the street (`street`)."
    )


class PhotoGroupUntiedOut(ResponseModel):
    """An outside photo group that names no one side of the measured outline, and why."""

    room_id: uuid.UUID
    name: str
    why: str = Field(
        description="In words: no side word in the name (a detail view), two side words (a "
        "corner view of two walls), a relative word with no side facing the street known, or "
        "a compass side the outline does not have."
    )


class StreetSideOut(ResponseModel):
    """The side of the lidar shell facing the street, from where the property capture's street
    picture was taken (`GEO_PHOTO_WALLS`, EVAL_REPORT 180): the side whose outward direction is
    nearest the bearing from the outline's centre to the camera."""

    side: Literal["north", "east", "south", "west"] | None = Field(
        description="The side facing the street; null when refused (`code`)."
    )
    bearing_deg: float | None = Field(
        description="From the outline's centre to the camera, degrees clockwise from north."
    )
    off_deg: float | None = Field(
        description="The bearing against the side's outward direction: 0 square on, 45 a "
        f"corner. Refused (`{E.GEO_PHOTO_CORNER}`) past 35."
    )
    distance_m: float | None = Field(description="From the outline's centre to the camera.")
    code: str | None = Field(
        description=f"`{E.GEO_PHOTO_NO_STREET}`: no street picture with a camera position, or "
        f"the camera inside the outline. `{E.GEO_PHOTO_CORNER}`: the camera looks at a corner. "
        "Null when found."
    )
    why: str | None = None
    taken: CapturedOut | None = Field(
        default=None,
        description="When the street picture was taken, as the capture read it: the date the "
        "street viewer showed, else `unknown` with the reason. Null with no street picture.",
    )


class SideRulerOut(ResponseModel):
    """One side as the ruler of a wall photo of it (EVAL_REPORT 186): send it with `tied_by`
    as `measurement.facade.side` (docs/api/OVERRIDES.md 4.1). The server checks every number
    against the study's shell."""

    side: Literal["north", "east", "south", "west"]
    width_ft: float = Field(description="The side's width (`width_m`), in feet.")
    height_ft: float = Field(
        description="The side's own wall height, in feet: the siding draft's wall height "
        "(`building_walls.height_ft`) less this side's ground where it is 0.5 m or more from "
        "the building's (a sloping lot, EVAL_REPORT 153). The ruler a photo of this wall is "
        "sized by."
    )
    from_: str = Field(alias="from", description="Where the two dimensions come from.")
    gather_id: uuid.UUID
    captured: CapturedOut = Field(
        description="When the lidar was flown, as the gather knows it: the days or window it "
        "stored (`GEO_SOURCE_DATES`), else the survey's year (`how` `name`), else unknown."
    )


class ShellSideOut(ResponseModel):
    side: Literal["north", "east", "south", "west"] = Field(
        description="The compass point nearest the side's outward normal."
    )
    azimuth_deg: float = Field(
        description="The side's outward normal, degrees from north: square to the outline's "
        "main wall direction, so a turned house's walls are measured along themselves."
    )
    width_m: float = Field(
        description="The side's width as an elevation of it shows it: the wall outline's edges "
        "facing within 60 degrees of the side, projected on its horizontal axis "
        "(`basis.geo.facade.side_width`, EVAL_REPORT 109.4). A wall's length only where the "
        "wall is the whole side; a wing, block or porch on that side reads long."
    )
    edges: int
    grade_m: float | None = Field(
        default=None,
        description="With `GEO_SHELL_SIDE_GRADES`: the ground at this side less the building's "
        "one ground (minus: this side's ground is lower, its wall taller). The median of the "
        "lidar ground points 0.5 to 2 m outside the roof outline on this side (EVAL_REPORT "
        "153; 0.5 to 3 m where the gather ran with `GEO_SHELL_SIDE_GRADE_RULE=ramp`, "
        "EVAL_REPORT 200). Null when it was not read or too few ground points are there.",
    )
    wall_height_m: float | None = Field(
        default=None,
        description="With `GEO_SHELL_SIDE_GRADES`: this side's own wall height, the ruler for "
        "a photo of this wall. `eave_main_m` less `grade_m` where the side's ground is 0.5 m "
        "or more from the building's (a sloping lot); otherwise `eave_main_m` itself. Where "
        "the gather ran with `GEO_SHELL_SIDE_GRADE_RULE=ramp` (EVAL_REPORT 200): `eave_main_m` "
        "less a share of `grade_m` that rises from none at 0.25 m to all of it at 0.5 m. Null "
        "when the sides' ground was not read. A draft for the engineer: the siding row keeps "
        "`eave_main_m`.",
    )
    view: Literal["front", "left", "right", "rear"] | None = Field(
        default=None,
        description="With `GEO_PHOTO_WALLS` and the side facing the street known: this side "
        "as an engineer names its elevation, standing in front of the house and facing it "
        "(`left` is the viewer's left). Null otherwise.",
    )
    faces_street: bool | None = Field(
        default=None,
        description="With `GEO_PHOTO_WALLS`: whether this is the side facing the street. Null "
        "when that side is not known.",
    )
    photo_groups: list[PhotoGroupOut] = Field(
        default_factory=list,
        description="With `GEO_PHOTO_WALLS`: the outside photo groups whose names say this "
        "side, so a wall photo of it is measured against this side's `width_m` and "
        "`wall_height_m` (EVAL_REPORT 180). Empty otherwise.",
    )
    ruler: SideRulerOut | None = Field(
        default=None,
        description="With `GEO_FACADE`, where this gather's shell is the one the study's "
        "exterior drafts use and its siding can be drafted: this side as the ruler of a wall "
        "photo of it (EVAL_REPORT 186). Null otherwise.",
    )


class BuildingWallsOut(ResponseModel):
    """The whole building's walls as the siding draft measures them (EVAL_REPORT 157): what a
    wall measured on a photo is completed with. Send `walls_ft`, `height_ft`, `from`,
    `gather_id` and `error_pct` as `measurement.facade.building` (docs/api/OVERRIDES.md 4.1)."""

    gather_id: uuid.UUID
    walls_ft: float = Field(description="Every wall's length together, in feet.")
    height_ft: float = Field(description="The wall height the siding draft uses, in feet.")
    gross_sf: float = Field(description="The two multiplied: the wall face before any opening.")
    error_pct: float = Field(
        description="The measured error of a siding drafted from the lidar shell, in percent."
    )
    from_: str = Field(alias="from", description="Where the two dimensions come from.")


class ShellOut(ResponseModel):
    """The building shell drafted from the lidar (`GEO_SHELL`, EVAL_REPORT 105), unpriced: what
    the measure tool offers as a facade's wall length (EVAL_REPORT 111)."""

    code: str | None = Field(description="The first part it refused, or null.")
    wall_outline: list[list[float]] = Field(
        default_factory=list,
        description="The walls (the roof outline less the overhang prior): `[longitude, "
        "latitude]` corners.",
    )
    overhang_m: float | None = None
    perimeter_m: float | None = None
    eave_main_m: float | None = Field(
        default=None, description="The main eave above the ground: the wall height."
    )
    sides: list[ShellSideOut] = Field(default_factory=list)
    kept_to_footprint: bool = Field(
        default=False,
        description="True when the roof the lidar first gave was over 1.5 times the building "
        "footprint on record, and this shell was read again from the points within 2 m of "
        "that footprint (`GEO_SHELL_KEEP`, EVAL_REPORT 154): a neighbouring roof or a tree "
        "joined to it is left out, and so is any part of the building the footprint does not "
        "show.",
    )
    street: StreetSideOut | None = Field(
        default=None,
        description="With `GEO_PHOTO_WALLS`: the side facing the street, or why it is not "
        "known. Null with the setting off.",
    )
    photo_groups_untied: list[PhotoGroupUntiedOut] = Field(
        default_factory=list,
        description="With `GEO_PHOTO_WALLS`: the outside photo groups that name no one side, "
        "with the reason. Empty otherwise.",
    )
    building_walls: BuildingWallsOut | None = Field(
        default=None,
        description="With `GEO_FACADE`, where this gather's shell is the one the study's "
        "exterior drafts use and its siding can be drafted: the building's walls for a facade "
        "measurement's `building` (EVAL_REPORT 157). Null otherwise.",
    )


class LidarOut(ResponseModel):
    project: str
    year: int | None
    points: int
    density_per_m2: float
    building: LidarBuildingOut | None
    code: str | None = Field(
        description=f"`{E.GEO_NO_BUILDING}` when no building points are near the pin; "
        f"`{E.GEO_LIDAR_FOOTPRINT_UNCERTAIN}` when the building reaches the edge of the area read."
    )
    skipped: list[str] = Field(
        default_factory=list,
        description="Newer projects over the point that had no point around it, passed over.",
    )
    credit: str
    terms_class: str
    terms_url: str
    captured: CapturedOut | None = Field(
        default=None,
        description="When the survey was flown, the most direct way known (`GEO_SOURCE_DATES`, "
        "EVAL_REPORT 178): the days its points over the building were flown, else its published "
        "collection window, else the year in its name. Null for a gather made without it.",
    )
    dates: LidarDatesOut | None = Field(
        default=None, description="Every way the survey's date was known, and where they disagree."
    )
    shell: ShellOut | None = Field(
        default=None,
        description="With `GEO_SHELL`: the building shell from the same lidar (null when not "
        "drafted).",
    )


class GatherOut(ResponseModel):
    id: uuid.UUID
    status: Literal["queued", "running", "succeeded", "failed"]
    code: str | None
    message: str
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    pin_version: int
    stale: bool = Field(
        description="Gathered at another point than the pin's current one (more than 1 m away)."
    )
    sources: list[dict[str, Any]] = Field(
        description="Each source asked: `source`, `kind`, `status` (`ok`, `blank`: outside its "
        "coverage, `none`: nothing there, `failed`), `code`, `seconds`, `year`."
    )


class PublicPropertyOut(ResponseModel):
    enabled: bool = Field(
        description="Whether this deployment gathers public sources (`PUBLIC_GEO`)."
    )
    gather: GatherOut | None = Field(description="The newest gather.")
    current: PublicViewOut | None
    history: list[PublicViewOut] = Field(description="Newest year first.")
    parcels: list[ParcelOut]
    site_check: SiteCheckOut | None
    lidar: LidarOut | None
    source_dates: SourceDatesOut | None = Field(
        default=None,
        description="When each source was captured, side by side, and whether they are years "
        "apart (EVAL_REPORT 178). Null without a succeeded gather.",
    )


class GatherIn(RequestModel):
    force: bool = Field(
        default=False,
        description="Gather again even when the same pin was gathered within `GEO_RECENT_HOURS`.",
    )


class GeoIncidentOut(ResponseModel):
    code: str
    source_id: str
    what: str = Field(description="The catalogue's meaning of the code.")
    occurrences: int
    first_seen_at: datetime
    last_seen_at: datetime
    last_study_id: uuid.UUID | None
    last_gather_id: uuid.UUID | None
    last_url: str | None
    last_http_status: int | None
    last_detail: str | None


class GeoIncidentListOut(ResponseModel):
    items: list[GeoIncidentOut]
