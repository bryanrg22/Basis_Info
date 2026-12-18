"""``GET /v1/capabilities``: the engineer overrides this deployment accepts (any signed-in
user; docs/api/OVERRIDES.md). Each flag is a setting read at request time, so the answer is
what the routes themselves enforce: an override the answer calls off is refused by its
route (409 or 422), never silently dropped."""

from __future__ import annotations

from fastapi import Request

from basis.api.routes.common import read_router
from basis.api.schemas.capabilities import CapabilitiesOut
from basis.config import Settings

reads = read_router(tags=["me"])


@reads.get(
    "/capabilities",
    summary="The engineer overrides this deployment accepts",
    description="Any signed-in user, with or without a firm. `object_exclusion` "
    "(`OBJECT_EXCLUSION`), `unit_cost_override` (`UNIT_COST_OVERRIDE`), "
    "`traced_measurement` (`TRACED_MEASUREMENT`), `property_capture` (`PROPERTY_CAPTURE`), "
    "`public_geo` (`PUBLIC_GEO`), `site_drafts` (`SITE_DRAFTS` with `TRACED_MEASUREMENT`) and "
    "`facade_measure` (`GEO_FACADE` with `TRACED_MEASUREMENT`), `facade_no_lens` "
    "(`GEO_FACADE_NO_LENS` with `facade_measure`), `raised_measure` "
    "(`MEASURE_RAISED_PLANE` with `TRACED_MEASUREMENT`) and `street_view` "
    "(`STREET_VIEW_PANEL` with `STREET_VIEW_BROWSER_KEY`, which `street_view_key` carries) "
    "follow their settings; "
    "`room_create` is always false. "
    "A client that gets anything but a 200 should offer none of them.",
)
async def get_capabilities(request: Request) -> CapabilitiesOut:
    settings: Settings = request.app.state.settings
    key = settings.street_view_browser_key
    street_key = key.get_secret_value() if settings.street_view_panel and key else None
    return CapabilitiesOut(
        object_exclusion=settings.object_exclusion,
        unit_cost_override=settings.unit_cost_override,
        traced_measurement=settings.traced_measurement,
        property_capture=settings.property_capture,
        public_geo=settings.public_geo,
        site_drafts=settings.site_drafts == "on" and settings.traced_measurement,
        facade_measure=settings.geo_facade and settings.traced_measurement,
        facade_no_lens=settings.geo_facade_no_lens
        and settings.geo_facade
        and settings.traced_measurement,
        raised_measure=settings.measure_raised_plane and settings.traced_measurement,
        street_view=street_key is not None,
        street_view_key=street_key,
        room_create=False,
    )
