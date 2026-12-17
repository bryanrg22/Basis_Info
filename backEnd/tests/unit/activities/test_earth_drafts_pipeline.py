"""The aerial 3D surface's drafts through ``process_assets`` (Postgres; EVAL_REPORT 176,
``MEASURE_DRAFTS_EARTH``).

The measured house of ``test_process_assets`` with its exterior rows, a confirmed pin, a gather
that found no lidar at the address, and a succeeded property capture that stored the surface's
heights (a synthetic gable house, ``tests/unit/geo/test_earth_surface.py``):

* **off** (the default): the rows wait for the engineer exactly as they do without the capture;
* **no_lidar**: the roof, siding and gutter rows are the surface's drafts, each saying so
  (``measure_source`` ``earth_draft``), priced, flagged for review like a lidar draft;
* **a lidar shell present**: the lidar's drafts, the same with the setting on or off;
* **no surface stored** (or one it could not read): the rows wait, saying why (both reasons);
* **the surface around an earlier pin**: not used.
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from lifecycletest_support import SeededStudy
from sqlalchemy import delete

from basis.activities import Deps
from basis.db.models import (
    Asset,
    CaptureView,
    Citation,
    CostEstimate,
    GeoGather,
    PropertyCapture,
    PropertyPin,
)
from basis.db.models import Takeoff as TakeoffRow
from basis.db.session import session_scope
from basis.domain import earth_drafts as ed
from basis.domain import measure_drafts as md
from basis.domain import unmeasured
from basis.domain.money_inputs import MISSING_INPUT
from basis.errors.codes import E
from basis.geo import trace

from ..geo.test_earth_surface import house as surface_house
from ..geo.test_parcels_and_lidar import LAT, LON
from .conftest import Env
from .test_measure_drafts_pipeline import add_exterior, seed_shell
from .test_measure_drafts_pipeline import snapshot as row_snapshot
from .test_no_formula_fallback_pipeline import LABELS, carrier, run
from .test_process_assets import MEASURED_FIELDS, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

D = Decimal
ON = {"measure_drafts_exterior": True, "measure_drafts_earth": "no_lidar"}
ASSET = re.compile("asset [0-9a-f-]{36}")


def surface_record(lat: float = LAT, lon: float = LON) -> dict[str, Any]:
    return {**surface_house("gable", quantum=1.0), "lat": lat, "lon": lon}


async def seed_no_lidar(
    deps: Deps,
    seeded: SeededStudy,
    *,
    surface: dict[str, Any] | None,
    notes: list[dict[str, Any]] | None = None,
) -> uuid.UUID:
    """A confirmed pin, a gather that found no lidar, and a succeeded capture."""
    capture_id = uuid.uuid4()
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            PropertyPin(
                study_id=seeded.study_id,
                lat=LAT,
                lon=LON,
                source="engineer",
                confirmed=True,
                version=1,
            )
        )
        session.add(
            GeoGather(
                id=uuid.uuid4(),
                study_id=seeded.study_id,
                status="succeeded",
                pin_version=1,
                lat=LAT,
                lon=LON,
                sources=[
                    {
                        "source": trace.FEDERAL_LIDAR_SOURCE,
                        "kind": "lidar",
                        "status": "none",
                        "code": E.GEO_NO_LIDAR,
                    }
                ],
                lidar=None,
                finished_at=datetime.now(UTC),
            )
        )
        session.add(
            PropertyCapture(
                id=capture_id,
                study_id=seeded.study_id,
                status="succeeded",
                pin_version=1,
                views=6,
                notes=notes or [],
                surface=surface,
                finished_at=datetime(2026, 12, 16, 12, 0, tzinfo=UTC),
            )
        )
    return capture_id


async def snapshot(deps: Deps, study_id: uuid.UUID, revision: int) -> list[str]:
    """The rows as :func:`row_snapshot` has them, less which of a label's rows carries its
    quantity (``lineage``: the component the row descends from; which of two roof rows waits
    and which is measured with it follows the order the rows are written in; the asset a
    second row names is new on each run)."""
    out = []
    for label, quantity, unit, formula, inputs, reason in await row_snapshot(
        deps, study_id, revision
    ):
        kept = {k: v for k, v in inputs.items() if k != "lineage"}
        if isinstance(kept.get(unmeasured.SOURCE_TEXT), str):
            kept[unmeasured.SOURCE_TEXT] = ASSET.sub("asset <id>", kept[unmeasured.SOURCE_TEXT])
        out.append(repr((label, quantity, unit, formula, sorted(kept.items()), reason)))
    return sorted(out)


async def clear(deps: Deps) -> None:
    async with session_scope(deps.sessionmaker) as session:
        for table in (Citation, CostEstimate, TakeoffRow, Asset):
            await session.execute(delete(table))


async def test_off_the_rows_wait_exactly_as_without_the_capture(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_no_lidar(deps, analyzed, surface=None)
    await run(deps, analyzed, activity_env, measure_drafts_exterior=True)
    without = await snapshot(deps, analyzed.study_id, 1)
    await clear(deps)
    async with session_scope(deps.sessionmaker) as session:
        await session.execute(
            PropertyCapture.__table__.update()
            .where(PropertyCapture.study_id == analyzed.study_id)
            .values(surface=surface_record())
        )
    rows = await run(deps, analyzed, activity_env, key="k-off", measure_drafts_exterior=True)
    assert await snapshot(deps, analyzed.study_id, 1) == without
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        assert md.DRAFT not in takeoff.inputs


async def test_no_lidar_the_rows_are_the_surfaces_drafts(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    capture_id = await seed_no_lidar(deps, analyzed, surface=surface_record())
    # The capture's views and the imagery date the viewer showed on one (EVAL_REPORT 178).
    async with session_scope(deps.sessionmaker) as session:
        for label, on_day, note in (
            ("aerial-close", date(2023, 5, 2), "status-bar"),
            ("aerial-wide", None, "the viewer showed no imagery date on this view"),
            ("street-front", date(2019, 1, 1), "status-bar"),
        ):
            session.add(
                CaptureView(
                    study_id=analyzed.study_id,
                    capture_id=capture_id,
                    pin_version=1,
                    kind="street" if label.startswith("street") else "aerial",
                    label=label,
                    lat=LAT,
                    lon=LON,
                    ground_alt_m=100,
                    range_m=150,
                    fov_deg=35,
                    heading_deg=0,
                    tilt_deg=0,
                    pixel_size_m=0.1,
                    width=10,
                    height=10,
                    uri=f"gs://test-bucket/{label}.png",
                    sha256="c" * 64,
                    bytes=1,
                    source="Google Earth",
                    captured_at=datetime.now(UTC),
                    imagery_on=on_day,
                    imagery_date_note=note,
                )
            )
    rows = await run(deps, analyzed, activity_env, **ON)
    for label in LABELS:
        asset, takeoff = carrier(rows, label)
        record = takeoff.inputs[md.DRAFT]
        # When the imagery under the surface was taken, from the aerial views only.
        assert record["source_dates"] == [
            {
                "source": "Google Earth",
                "what": "Google Earth imagery",
                "start": "2023-05-02",
                "end": "2023-05-02",
                "precision": "day",
                "how": "published",
                "note": "the imagery date Google Earth shows in its status bar, on 1 of 2 views",
            }
        ]
        assert takeoff.inputs["source_dates"] == "Google Earth imagery 2023-05-02 (published)"
        assert record["drawn_by"] == ed.DRAWN_BY and record["verified"] is False
        assert record["settings"]["MEASURE_DRAFTS_EARTH"] == "no_lidar"
        assert takeoff.inputs["capture_id"] == str(capture_id)
        assert takeoff.quantity > 0 and MISSING_INPUT not in takeoff.inputs
        assert takeoff.inputs[unmeasured.SOURCE] == "earth_draft"
        assert "aerial 3D surface" in takeoff.inputs[unmeasured.SOURCE_TEXT]
        assert md.DRAFT_UNVERIFIED in (asset.review_reason or "")
        assert "lidar" not in takeoff.formula
    # The roof: about 14 x 9 m in plan at 30 degrees, in square feet.
    _, roof = carrier(rows, "roof")
    want = D(14 * 9) / D("0.8660254") * md.SF_PER_M2
    assert abs(roof.quantity - want) / want < D("0.12")


async def test_a_lidar_shell_wins_with_the_setting_on(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_shell(deps, analyzed)
    async with session_scope(deps.sessionmaker) as session:
        session.add(
            PropertyCapture(
                study_id=analyzed.study_id,
                status="succeeded",
                pin_version=1,
                views=6,
                surface=surface_record(),
                finished_at=datetime.now(UTC),
            )
        )
    await run(deps, analyzed, activity_env, measure_drafts_exterior=True)
    off = await snapshot(deps, analyzed.study_id, 1)
    await clear(deps)
    rows = await run(
        deps, analyzed, activity_env, key="k-on", **{**ON, "measure_drafts_earth": "no_shell"}
    )
    assert await snapshot(deps, analyzed.study_id, 1) == off
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs[md.DRAFT]["drawn_by"] == md.SHELL_DRAWN_BY


@pytest.mark.parametrize(
    ("surface", "notes", "words", "code"),
    [
        (None, None, "did not read the aerial 3D surface", E.AERIAL_NO_SURFACE),
        (
            None,
            [{"part": "surface", "code": E.AERIAL_SURFACE_UNREAD, "message": "x"}],
            "could not be read",
            E.AERIAL_SURFACE_UNREAD,
        ),
        ({"readings": []}, None, "earlier pin", None),
        (
            {**surface_house("flat", pitch=0.0, eave=1.0), "lat": LAT, "lon": LON},
            None,
            "nothing stands",
            E.AERIAL_NO_BUILDING,
        ),
    ],
)
async def test_no_usable_surface_the_rows_wait_with_both_reasons(
    deps: Deps,
    analyzed: SeededStudy,
    activity_env: Env,
    surface: dict[str, Any] | None,
    notes: list[dict[str, Any]] | None,
    words: str,
    code: str | None,
) -> None:
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    await seed_no_lidar(deps, analyzed, surface=surface, notes=notes)
    rows = await run(deps, analyzed, activity_env, **ON)
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs[MISSING_INPUT] == unmeasured.CODES[label]
        why = takeoff.inputs["draft_not_used"]
        assert why.startswith("the newest public records gather found no lidar at this address")
        assert words in why
        if code is not None:
            assert code in why
        assert takeoff.inputs["draft_not_used_code"] == E.GEO_NO_LIDAR


async def test_a_grid_centred_on_the_footprint_is_matched_by_its_pin(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    """Section 176.5: the grid is centred on the footprint on record, 3 m from the pin here; the
    record keeps the pin it was read for, which is what is matched to the study's pin."""
    await seed_extraction(deps, analyzed, MEASURED_FIELDS)
    await add_exterior(deps, analyzed)
    south = LAT - math.degrees(3.0 / 6_371_008.8)
    record = {**surface_record(lat=south), "pin_lat": LAT, "pin_lon": LON}
    record["centred_on"] = "footprint on record"
    await seed_no_lidar(deps, analyzed, surface=record)
    rows = await run(deps, analyzed, activity_env, **ON)
    for label in LABELS:
        _, takeoff = carrier(rows, label)
        assert takeoff.inputs[md.DRAFT]["drawn_by"] == ed.DRAWN_BY, label
