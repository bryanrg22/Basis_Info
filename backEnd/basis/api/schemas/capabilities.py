"""``GET /v1/capabilities``: which engineer overrides this deployment accepts.

The app asks once per session and offers an override only when its flag is true, so a
deployment with a setting off shows exactly what it showed before the override existed
(docs/api/OVERRIDES.md, EVAL_REPORT section 90).
"""

from __future__ import annotations

from pydantic import Field

from basis.api.schemas.common import ResponseModel


class CapabilitiesOut(ResponseModel):
    object_exclusion: bool = Field(
        description="`PATCH .../photos/{document_id}/objects/{object_id}` marks a detected "
        "object Not counted (and counts it again) at the components review "
        "(setting `OBJECT_EXCLUSION`)."
    )
    unit_cost_override: bool = Field(
        description="`asset` and `component` corrections accept `unit_cost` and "
        "`unit_cost_source`, the engineer's unit price (setting `UNIT_COST_OVERRIDE`)."
    )
    traced_measurement: bool = Field(
        description="`asset` corrections accept `measurement`, a shape the engineer traced on "
        "an image whose quantity the server computes (docs/api/OVERRIDES.md section 4; "
        "setting `TRACED_MEASUREMENT`)."
    )
    property_capture: bool = Field(
        default=False,
        description="`POST .../property/captures` takes pictures of the property in the "
        "background (setting `PROPERTY_CAPTURE`; docs/api/PROPERTY_CAPTURE.md).",
    )
    public_geo: bool = Field(
        default=False,
        description="`POST .../property/public` gathers the property's public records: "
        "government imagery, parcels and lidar (setting `PUBLIC_GEO`; docs/api/PUBLIC_GEO.md).",
    )
    site_drafts: bool = Field(
        default=False,
        description="`POST .../property/site-drafts` drafts a site item's outline from the "
        "engineer's box on a top-down view (setting `SITE_DRAFTS`; docs/api/MEASURE_DRAFTS.md).",
    )
    facade_measure: bool = Field(
        default=False,
        description="`asset` corrections accept a `measurement` in space `facade`: a wall and "
        "its openings clicked on a photo, scaled by the wall's length (settings `GEO_FACADE` "
        "and `TRACED_MEASUREMENT`; docs/api/OVERRIDES.md section 4.1).",
    )
    facade_no_lens: bool = Field(
        default=False,
        description='A `measurement` in space `facade` may carry `no_lens: "v1"` on a wall '
        "whose photo has no lens: sized by the four corners of a known rectangle, or near "
        "square-on within a stated bound, instead of by a focal length solved from the wall's "
        "own lines (settings `GEO_FACADE_NO_LENS`, `GEO_FACADE` and `TRACED_MEASUREMENT`; "
        "docs/api/OVERRIDES.md section 4.1; EVAL_REPORT 187).",
    )
    raised_measure: bool = Field(
        default=False,
        description="`asset` corrections accept a lon/lat `measurement` on a property "
        "capture's view with `raised`: the traced shapes' height above the ground and the "
        "camera's, so a roof edge is measured on its own plane rather than the ground's "
        "(settings `MEASURE_RAISED_PLANE` and `TRACED_MEASUREMENT`; docs/api/OVERRIDES.md "
        "section 4.2).",
    )
    street_view: bool = Field(
        default=False,
        description="The Property page offers the street-level viewer and `POST "
        ".../property/street-views` saves a view (setting `STREET_VIEW_PANEL` with "
        "`STREET_VIEW_BROWSER_KEY`; docs/api/PROPERTY_CAPTURE.md, Looking around).",
    )
    street_view_key: str | None = Field(
        default=None,
        description="The browser key the page loads the street-level viewer with, while "
        "`street_view` is true (else null). A browser key is public by design; the "
        "deployment restricts it to the app's origins by HTTP referrer.",
    )
    room_create: bool = Field(
        description="The rooms review accepts a `room_create` correction. Always false: "
        "the API has no such correction yet (web/FRONTEND_BACKLOG.md section 14)."
    )
