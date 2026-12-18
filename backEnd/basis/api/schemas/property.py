"""Property pictures: the pin, the captures and their views (docs/api/PROPERTY_CAPTURE.md)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import Field, model_validator

from basis.api.schemas.common import LINE_PATTERN, RequestModel, ResponseModel


class PinIn(RequestModel):
    """The whole pin: the address, the point (both or neither) and the engineer's
    confirmation that the point is on the right house."""

    # One line of visible text: PostgreSQL text refuses NUL, which answered 500 here (found
    # by the Schemathesis contract test, 2026-11-26); control characters are refused too.
    address: str | None = Field(default=None, min_length=1, max_length=300, pattern=LINE_PATTERN)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    confirmed: bool = Field(
        default=False,
        description="The point is on the right house. Needs `lat` and `lon`. Nothing should "
        "be measured on the views until it is true.",
    )

    @model_validator(mode="after")
    def _whole(self) -> PinIn:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("send both lat and lon, or neither")
        if self.address is None and self.lat is None:
            raise ValueError("send an address, a point, or both")
        if self.confirmed and self.lat is None:
            raise ValueError("only a point can be confirmed")
        return self


class PlacementBuildingOut(ResponseModel):
    outline: list[list[float]] = Field(
        description="The building's footprint on record, `[lon, lat]` corners (open ring)."
    )
    area_m2: float
    address_on_record: bool = Field(
        description="The footprint layer records the typed house number and street for it."
    )


class PlacementAddressPointOut(ResponseModel):
    found: bool = Field(description="The address points hold the typed number and street.")
    to_search_m: float | None = Field(
        description="From the search's point to the address point, metres."
    )
    placement: str | None = Field(
        description="Where the address point was put, as its source records it "
        "(`Structure - Rooftop`, `Site`, `Unknown` ...)."
    )
    places: int = Field(description="Places near the search carrying the address.")
    direction_dropped: bool = Field(
        description="Matched only with the street's direction (East, West ...) ignored."
    )
    spelling_close: bool = Field(
        default=False,
        description="Matched only one letter away from the street as typed (a letter changed, "
        "added, dropped or two swapped), at the one place carrying it (EVAL_REPORT 140).",
    )


class PlacementParcelOut(ResponseModel):
    """The parcel tier of the placement check (`CAPTURE_PIN_PARCEL`, EVAL_REPORT 174)."""

    tied: bool = Field(
        description="One lot carried the typed address and one building stood on it."
    )
    source: str | None = Field(description="The registry's parcel layer that answered.")
    parcel_id: str | None = Field(description="The lot's id in that layer.")
    lots: int = Field(description="Lots within 200 m of the search's point carrying the address.")
    buildings: int = Field(description="Buildings on record (40 m2 or more) standing on the lot.")
    why: str | None = Field(description="Why nothing was tied; null when tied.")
    match: str | None = Field(
        default=None,
        description="How the lot's site address matched the typed one: `exact`, "
        "`direction_dropped` (the roll writes the street without its East, West ...) or "
        "`number_range` (the roll names a range or pair of numbers holding the typed one, "
        "`351-353`); null when no lot matched (EVAL_REPORT 177).",
    )


class PlacementGeocoderOut(ResponseModel):
    """The geocoder tier of the placement check (`CAPTURE_PIN_GEOCODER`, EVAL_REPORT 177): a
    second source's point for the typed address, where the records were read again."""

    asked: bool = Field(
        description="The tier was asked (the check had refused for want of a record)."
    )
    source: str = Field(description="The geocoder asked (`us-census-geocoder`).")
    found: bool = Field(description="The geocoder matched the typed address.")
    point: list[float] | None = Field(
        description="The geocoder's point, `[lon, lat]`: on the street (an address range), "
        "never the pin itself."
    )
    to_search_m: float | None = Field(description="From the search's point to `point`, metres.")
    matched: str | None = Field(description="The address the geocoder matched, as it spells it.")
    tied: bool = Field(
        description="The records round `point` tied the address to `building` (`by` says which "
        "record)."
    )
    why: str | None = Field(description="Why nothing was tied; null when tied.")


class PlacementDwellingOut(ResponseModel):
    """The dwelling tier of the placement check (`CAPTURE_PIN_DWELLING`, EVAL_REPORT 182): which
    of several buildings carrying the typed address is the house."""

    tied: bool = Field(description="The rule named one building as the dwelling (`by: dwelling`).")
    rule: str = Field(description="The rule that decided (`largest_nearest_street`).")
    min_ratio: float = Field(
        description="How many times the next building's area the largest had to be."
    )
    street_margin_m: float | None = Field(
        description="How much nearer the typed street than any other the largest had to be, "
        "metres (null: the street was not asked)."
    )
    buildings: int = Field(description="Buildings on record (40 m2 or more) carrying the address.")
    areas_m2: list[float] = Field(description="Their areas, largest first (at most 20), m2.")
    ratio: float | None = Field(
        description="The largest building's area over the next's: the size margin."
    )
    spread_m: float | None = Field(
        description="The greatest distance between two of the buildings, metres."
    )
    street_gap_m: float | None = Field(
        description="How much nearer the typed street the nearest building is than the next, "
        "metres: the street margin. Null when the street step was not reached or no street of "
        "the typed name was found."
    )
    why: str | None = Field(description="Why nothing was named; null when tied.")
    code: str | None = Field(
        description="The tier's reason code when nothing was named (BASIS-GEO-036 to -040); "
        "the check's own `code` stays the refusal it answered."
    )


class PlacementCheckOut(ResponseModel):
    """Which building the typed address names near the search's point (EVAL_REPORT 140,
    `CAPTURE_PIN_CHECK`). Null when nothing checked the point: the engineer placed it, the
    check is off, or the pin predates it."""

    status: Literal["on_building", "moved", "refused", "unchecked"] = Field(
        description="`on_building`: the search's point is on the building the address names. "
        "`moved`: the address names a building the search's point is not on (`applied` says "
        "whether the pin was put on it). `refused`: no single building could be tied to the "
        "address; the pin is where the search put it (`why`). `unchecked`: the footprints "
        "could not be read."
    )
    by: Literal["address_point", "recorded_address", "parcel", "dwelling", "pin"] | None = Field(
        description="What tied the address to the building: the address point for the typed "
        "number and street, the footprint's recorded address, `parcel` (`CAPTURE_PIN_PARCEL` "
        "on: the one lot near carrying the typed address and the one building on it, "
        "EVAL_REPORT 174), or `dwelling` (`CAPTURE_PIN_DWELLING` on: of several buildings "
        "carrying the address, the one clearly largest and nearest the typed street, "
        "EVAL_REPORT 182). `pin` (the point's position alone) is never produced by the "
        "product's check, which refuses instead (EVAL_REPORT 140.4); null when refused or "
        "unchecked."
    )
    applied: bool = Field(
        description="The pin was moved onto `building` (`CAPTURE_PIN_CHECK=move`)."
    )
    searched: list[float] = Field(description="Where the search put the point, `[lon, lat]`.")
    point: list[float] | None = Field(description="A point on `building`, `[lon, lat]`.")
    moved_m: float | None = Field(description="From `searched` to `point`, metres.")
    building: PlacementBuildingOut | None
    address_point: PlacementAddressPointOut | None
    why: str | None
    code: str | None = Field(
        description="The error code (docs/ERROR_CODES.md) when refused or unchecked."
    )
    disagreement: str | None = Field(
        description="Set when the search's point is on one building and the records tie the "
        "address to another."
    )
    parcel: PlacementParcelOut | None = Field(
        default=None,
        description="The parcel tier's answer (`CAPTURE_PIN_PARCEL`, EVAL_REPORT 174); null "
        "when the tier is off or was not asked (a record named a building, or the records "
        "disagree).",
    )
    geocoder: PlacementGeocoderOut | None = Field(
        default=None,
        description="The geocoder tier's answer (`CAPTURE_PIN_GEOCODER`, EVAL_REPORT 177); null "
        "when the tier is off or was not asked. When `tied`, the building was found by reading "
        "the records round the geocoder's point: show that the search's point was elsewhere "
        "(`moved_m`).",
    )
    dwelling: PlacementDwellingOut | None = Field(
        default=None,
        description="The dwelling tier's answer (`CAPTURE_PIN_DWELLING`, EVAL_REPORT 182); null "
        "when the tier is off or was not asked (fewer than two buildings carry the address). "
        "When `tied`, say that several buildings carry the address and the largest one on the "
        "street was taken for the house, so the engineer looks before confirming.",
    )


class PinOut(ResponseModel):
    address: str | None
    lat: float | None
    lon: float | None
    source: Literal["engineer", "search"] = Field(
        description="`search`: the capture's address search placed the point; `engineer`: "
        "placed or moved by hand."
    )
    place_label: str | None = Field(description="What the search matched, as shown.")
    placement_check: PlacementCheckOut | None = Field(
        default=None,
        description="Which building the typed address names near the search's point "
        "(EVAL_REPORT 140). Show the building's outline with the pin, and say so plainly when "
        "the pin is not on it.",
    )
    confirmed: bool
    confirmed_at: datetime | None
    version: int = Field(description="Also the `ETag`.")
    updated_at: datetime


class ViewOut(ResponseModel):
    id: uuid.UUID
    kind: Literal["aerial", "oblique", "history", "street"]
    label: str = Field(
        description="`aerial-close`, `aerial-wide`, `side-south` ..., `history-YYYY-MM-DD` "
        "(a dated top-down view with `aerial-close`'s camera), `street-front`."
    )
    lat: float = Field(description="The point the camera looks at (the view's centre).")
    lon: float
    ground_alt_m: float
    range_m: float = Field(description="Camera to the point, metres.")
    fov_deg: float = Field(description="Vertical field of view.")
    heading_deg: float
    tilt_deg: float = Field(description="0 looks straight down.")
    pixel_size_m: float | None = Field(
        description="Metres per pixel at the centre, top-down views only (`2 * range * "
        "tan(fov / 2) / height`; EVAL_REPORT 98: within 2.0 to 2.6 % of the imagery's own "
        "scale bar, not checked against a measured length). Null for tilted views, which "
        "must not be measured on."
    )
    imagery_date: str | None = Field(
        description="As the imagery showed it (`M/D/YYYY`, read off the viewer's status bar; "
        "EVAL_REPORT 99); null when it could not be read (`imagery_date_note` says why)."
    )
    imagery_on: date | None = Field(
        default=None,
        description="`imagery_date` as a date (what a measurement's `captured_on` takes).",
    )
    imagery_date_note: str | None = Field(
        default=None,
        description="How the date was read (`status-bar`, `..., matches the address`), or why "
        "it was not. Null on views taken before EVAL_REPORT 99.",
    )
    leaf: Literal["leaf-off", "leaf-on", "unknown"] | None = Field(
        default=None,
        description="Trees bare or in leaf on the imagery date, by the month and the latitude "
        "(EVAL_REPORT 99); `unknown` between seasons, for a date known only to the year, or "
        "undated. Null on views taken before EVAL_REPORT 99.",
    )
    green_share: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Share of green vegetation pixels in a top-down view: supporting evidence "
        "for `leaf`, not the label itself (lawns and evergreens are green in every season).",
    )
    camera_lat: float | None = Field(
        default=None,
        description="Street-level views: where the camera stood (the panorama); `lat`, `lon` "
        "are the house it looks at, `heading_deg` from the one to the other.",
    )
    camera_lon: float | None = Field(default=None)
    width: int
    height: int
    sha256: str
    source: str = Field(description="The provenance line to show with the view.")
    captured_at: datetime
    pin_version: int
    stale: bool = Field(
        description="Taken at another point than the pin's current one (more than 1 m away); "
        "confirming the pin or editing its address does not make a view stale."
    )


class CaptureNoteOut(ResponseModel):
    part: Literal["history", "street", "date", "terrain", "surface"] = Field(
        description="`surface`: the aerial 3D surface's heights (`CAPTURE_EARTH_SURFACE`, "
        "EVAL_REPORT 176) could not be read."
    )
    code: str = Field(
        description="The `BASIS-CAPTURE-<nnn>` (docs/ERROR_CODES.md); for the `surface` part the "
        "`BASIS-AERIAL-<nnn>` that the heights could not be read."
    )
    message: str = Field(description="What to tell the engineer; never names the provider.")


class CaptureOut(ResponseModel):
    id: uuid.UUID
    status: Literal["queued", "waiting", "running", "succeeded", "failed"]
    code: str | None = Field(description="The `BASIS-CAPTURE-<nnn>` of the last pause or failure.")
    message: str = Field(
        description="What to tell the engineer, in plain words; never names the imagery "
        "provider. A pause's end is `resume_at` (show it in the engineer's time)."
    )
    resume_at: datetime | None
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    pin_version: int
    views: list[ViewOut] = Field(default_factory=list)
    notes: list[CaptureNoteOut] = Field(
        default_factory=list,
        description="Parts that did not work while the capture went on (EVAL_REPORT 99): "
        "history, street level, an unread date. The capture still succeeded.",
    )
    measure_on: uuid.UUID | None = Field(
        default=None,
        description="The view suggested for measuring paved areas: the newest leaf-off "
        "top-down view, else the newest dated top-down view. The engineer may pick another "
        "(a date before a renovation, for example).",
    )


class PropertyOut(ResponseModel):
    pin: PinOut | None
    capture: CaptureOut | None = Field(description="The newest capture, with its views.")
    enabled: bool = Field(description="Whether this deployment takes captures.")


class CaptureListOut(ResponseModel):
    items: list[CaptureOut]


class CaptureIn(RequestModel):
    force: bool = Field(
        default=False,
        description="Capture again even when a capture of the same pin succeeded within "
        "`CAPTURE_RECENT_HOURS`.",
    )


class IncidentOut(ResponseModel):
    code: str
    what: str = Field(description="The catalogue's meaning of the code.")
    occurrences: int
    first_seen_at: datetime
    last_seen_at: datetime
    last_study_id: uuid.UUID | None
    last_capture_id: uuid.UUID | None
    last_url: str | None
    last_http_status: int | None
    last_detail: str | None
    last_evidence: str | None = Field(
        description="Storage prefix holding the screenshot, HTML and page record."
    )


class IncidentListOut(ResponseModel):
    items: list[IncidentOut]


class CaptureHealthOut(ResponseModel):
    """`GET /v1/ops/health`'s `property_capture` member."""

    enabled: bool
    worker: dict[str, str | None] = Field(
        description="`status`: `up`, `down` (no sign for 90 s) or `never`; `seen_at`."
    )
    breaker: dict[str, str | int | None] = Field(
        description="`state` (`closed`, `open`, `half_open`: lapsed, the next capture is the "
        "trial), `open_until`, `opened_at`, `code`, `reason`, `trips` (consecutive)."
    )
    used: dict[str, int] = Field(
        description="Navigations in their windows and the caps: `loads_hour`, "
        "`loads_hour_cap`, `loads_day`, `loads_day_cap`, `moves_hour`, `moves_hour_cap`."
    )
    last_success_at: datetime | None
    last_navigation_at: datetime | None
    capturing: bool = Field(description="A worker holds the capture lease now.")


# The panorama ids the street-level viewer hands out: letters, digits, '-' and '_' (the
# service's own ids are 22 characters; a visitor's photo sphere is longer and starts with
# `CIHM0og` or `AF1Qip`, refused by the route with its own code). Listed by character, not a
# shorthand class (EVAL_REPORT 125).
PANO_ID_PATTERN = r"^[A-Za-z0-9_-]{1,200}$"


class StreetViewIn(RequestModel):
    """One view to save: the panorama and the engineer's camera direction."""

    pano_id: str = Field(pattern=PANO_ID_PATTERN, description="The panorama's id.")
    heading_deg: float = Field(
        ge=0, lt=360, description="Clockwise from north, in [0, 360) (the client normalises)."
    )
    pitch_deg: float = Field(ge=-90, le=90, description="Up is positive.")
    zoom: float = Field(ge=0, le=5, description="The viewer's zoom (0: widest).")
    note: str | None = Field(
        default=None,
        min_length=1,
        max_length=300,
        pattern=LINE_PATTERN,
        description="What the view shows, in the engineer's words (one line).",
    )
    label: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        pattern=LINE_PATTERN,
        description="The component label the view is for (`driveway`, `fence`): set by "
        '"Check from the street" on an outside row at the assets review, so the view shows '
        "on that label's rows in every revision. It must be a label of the study's "
        "components. Omitted for a view of the property as a whole.",
    )


class StreetViewOut(ResponseModel):
    id: uuid.UUID
    pano_id: str
    heading_deg: float
    pitch_deg: float
    zoom: float
    note: str | None
    label: str | None = Field(description="The component label the view was saved for, or null.")
    saved_by: uuid.UUID
    saved_at: datetime


class StreetViewListOut(ResponseModel):
    items: list[StreetViewOut] = Field(description="Oldest first.")
    limit: int = Field(description="Most views a study keeps (`STREET_VIEW_MAX_SAVED`).")
    enabled: bool = Field(
        description="New views can be saved (`GET /v1/capabilities` `street_view`)."
    )
