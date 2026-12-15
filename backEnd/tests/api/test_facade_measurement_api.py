"""A facade measurement on the decision route (docs/api/OVERRIDES.md section 4.1, EVAL_REPORT
111): accepted while ``GEO_FACADE`` is on and stored as sent, with an engineer's edit of a
draft kept as its ``original`` (the deepest body the request schema takes); refused with a 422
at ``after`` while it is off, for a bad body (plain words, the metrology's code), and when the
photo is not a document of the study; nothing is written on a refusal."""

from __future__ import annotations

import copy
import math
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_decisions import assert_nothing_written, decision, study_at

from basis.db.enums import Stage
from basis.db.models import Correction, GeoGather, PropertyPin
from basis.db.session import session_scope
from basis.domain import traced
from basis.errors.codes import E
from basis.geo.geometry import from_mercator, to_mercator
from basis.storage import LocalStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "domain"))
from test_traced_facade import body as facade_body  # noqa: E402

pytestmark = pytest.mark.integration


@pytest.fixture
async def facade_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    app = build_api_app(
        api_settings(database_url, geo_facade=True), sessionmaker, storage, verifier
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


def on_photo(photo: str, **over: Any) -> dict[str, Any]:
    value = facade_body(**over)
    value["image"]["document_id"] = photo
    value["view"]["id"] = photo
    return value


async def reject(api: Api, sid: str, asset: str, after: dict[str, Any]) -> httpx.Response:
    correction = {"entity_type": "asset", "entity_id": asset, "after": after, "reason": None}
    return await api.post(
        "alice",
        f"/v1/studies/{sid}/decisions",
        decision("assets_review", 2, "reject", corrections=[correction]),
    )


async def test_a_facade_is_accepted_and_stored_as_sent_with_its_original(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    draft = on_photo(targets["photo"], drawn_by="model:gpt-6.1-sol@facade-v1", verified=False)
    edit = on_photo(targets["photo"], drawn_by="engineer", verified=True, original=draft)
    edit["facade"]["wall"][2][1] -= 3
    response = await reject(facade_api, sid, targets["asset"], {"measurement": edit})
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": edit}


async def test_off_is_refused_and_the_typed_quantity_still_works(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    response = await reject(api, sid, targets["asset"], {"measurement": on_photo(targets["photo"])})
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    assert error["type"] == "correction_value"
    assert error["detail"].startswith("facade measurements are turned off on this deployment")
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
    caps = (await api.get("alice", "/v1/capabilities")).json()
    assert caps["facade_measure"] is False


async def test_a_bad_facade_and_a_foreign_photo_are_422(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    flipped = on_photo(targets["photo"])
    wall = flipped["facade"]["wall"]
    flipped["facade"]["wall"] = [wall[3], wall[2], wall[1], wall[0]]
    no_lens = on_photo(targets["photo"])
    del no_lens["facade"]["lens"]
    no_lens["facade"]["openings"] = []
    no_lens["facade"]["wall"] = [
        [100, 600],
        [700, 560],
        [700, 140],
        [100, 100],
    ]  # verticals parallel
    for bad, says in (
        (flipped, "measurement.facade.wall must run bottom-left"),
        (no_lens, f"[{E.GEO_FACADE_NO_FOCAL}]"),
    ):
        response = await reject(facade_api, sid, targets["asset"], {"measurement": bad})
        assert response.status_code == 422, response.text
        [error] = response.json()["errors"]
        assert error["type"] == "correction_value" and says in error["detail"]
    foreign = copy.deepcopy(on_photo(targets["photo"]))
    foreign["image"]["document_id"] = str(uuid.uuid4())
    response = await reject(facade_api, sid, targets["asset"], {"measurement": foreign})
    assert response.status_code == 422
    assert response.json()["errors"][0]["type"] == "correction_target"
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)


async def test_a_facade_sized_by_its_height_is_accepted_and_one_with_no_ruler_is_422(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """EVAL_REPORT 152: the wall's height from grade to the eave (the lidar shell's) is a
    ruler as its length is; with both, no lens is needed."""
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    none = on_photo(targets["photo"])
    del none["facade"]["wall_length_ft"], none["facade"]["wall_length_from"]
    response = await reject(facade_api, sid, targets["asset"], {"measurement": none})
    assert response.status_code == 422, response.text
    errors = response.json()["errors"]
    assert {e["type"] for e in errors} == {"correction_value"}
    said = " ".join(e["detail"] for e in errors)
    assert "measurement.facade.wall_height_ft or wall_length_ft is required" in said
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
    by_height = copy.deepcopy(none)
    by_height["facade"] |= {
        "wall_height_ft": 3.2 / 0.3048,
        "wall_height_from": "the lidar shell's eave",
    }
    del by_height["facade"]["lens"]  # tilted and turned: the wall's own lines give the lens
    response = await reject(facade_api, sid, targets["asset"], {"measurement": by_height})
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": by_height}


# ------------------------------------------------- the rest of the building (EVAL_REPORT 157)

LAT, LON = 41.6, -93.6


async def with_shell(
    sessionmaker: async_sessionmaker[AsyncSession], sid: str, *, confirmed: bool = True
) -> str:
    """A confirmed pin and a succeeded gather whose lidar shell is a 16 x 10 m building with a
    3 m eave, as the geo worker leaves them. Returns the gather's id."""
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    ring = [
        list(from_mercator(cx + e / k, cy + n / k)) for e, n in ((-8, -5), (8, -5), (8, 5), (-8, 5))
    ]
    async with session_scope(sessionmaker) as session:
        session.add(
            PropertyPin(
                study_id=uuid.UUID(sid),
                lat=LAT,
                lon=LON,
                source="engineer",
                version=1,
                confirmed=confirmed,
            )
        )
        gather = GeoGather(
            study_id=uuid.UUID(sid),
            status="succeeded",
            pin_version=1,
            lat=LAT,
            lon=LON,
            finished_at=datetime.now(UTC),
            lidar={
                "project": "IA_Test_2020",
                "year": 2020,
                "points": 9000,
                "density_per_m2": 4.0,
                "building": None,
                "code": None,
                "credit": "U.S. Geological Survey",
                "terms_class": "public_domain",
                "terms_url": "https://www.usgs.gov/",
                "shell": {
                    "method": "lidar-shell-v1",
                    "code": None,
                    "wall_outline": ring,
                    "overhang_m": 0.4572,
                    "eave_main_m": 3.0,
                },
            },
        )
        session.add(gather)
        await session.flush()
        return str(gather.id)


async def test_the_buildings_walls_are_offered_and_complete_a_wall_on_a_photo(
    facade_api: Api, api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """With ``GEO_FACADE`` the public records answer offers the building's walls from the
    study's lidar shell; sent back as ``facade.building`` they are accepted and stored as
    sent; while the setting is off they are not offered."""
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    gid = await with_shell(sessionmaker, sid)
    path = f"/v1/studies/{sid}/property/public"
    off = (await api.get("alice", path)).json()
    assert off["lidar"]["shell"]["building_walls"] is None
    walls = (await facade_api.get("alice", path)).json()["lidar"]["shell"]["building_walls"]
    assert walls["gather_id"] == gid and walls["error_pct"] == 6.4
    assert walls["walls_ft"] == pytest.approx(52 / 0.3048, rel=0.005)
    assert walls["height_ft"] == pytest.approx(3.0 / 0.3048, abs=0.005)
    assert walls["gross_sf"] == pytest.approx(walls["walls_ft"] * walls["height_ft"], abs=0.01)
    assert walls["from"] == (
        "the lidar shell's walls and wall height, USGS 3DEP lidar IA_Test_2020 (2020)"
    )
    building = {k: v for k, v in walls.items() if k != "gross_sf"}
    body = on_photo(targets["photo"], facade={"building": building})
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": body}
    # What the activity will compute from the stored body: the whole building, not one wall.
    got = traced.measure(row.after["measurement"])
    alone = traced.measure(on_photo(targets["photo"]))
    assert got.quantity > 3 * alone.quantity
    assert got.facade is not None
    assert float(got.facade["building"]["gross_sf"]) == pytest.approx(walls["gross_sf"], abs=0.01)


async def test_a_building_that_is_not_the_studys_shell_is_422_and_nothing_is_written(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    mine = {
        "walls_ft": 170.6,
        "height_ft": 9.84,
        "from": "the lidar shell",
        "gather_id": str(uuid.uuid4()),
        "error_pct": 6.4,
    }

    async def refused(building: dict[str, Any]) -> dict[str, Any]:
        body = on_photo(targets["photo"], facade={"building": building})
        response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
        assert response.status_code == 422, response.text
        [error] = response.json()["errors"]
        await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
        return dict(error)

    # No shell at all: a building that names a gather has nothing to be checked against.
    error = await refused(mine)
    assert error["type"] == "correction_target"
    assert "the study has no building shell to take the walls from" in error["detail"]
    gid = await with_shell(sessionmaker, sid)
    path = f"/v1/studies/{sid}/property/public"
    walls = (await facade_api.get("alice", path)).json()["lidar"]["shell"]["building_walls"]
    good = {k: v for k, v in walls.items() if k != "gross_sf"}
    # Another gather's id.
    error = await refused({**good, "gather_id": mine["gather_id"]})
    assert error["type"] == "correction_target" and gid in error["detail"]
    assert "is not the public records gather the study's building shell is from" in error["detail"]
    # The sender's own walls, height or error under the shell's name.
    for key in ("walls_ft", "height_ft", "error_pct"):
        error = await refused({**good, key: good[key] + 1})
        assert error["type"] == "correction_value"
        assert f"measurement.facade.building.{key} must be " in error["detail"]
        assert "the shell's own" in error["detail"]
    error = await refused({k: v for k, v in good.items() if k != "error_pct"})
    assert "measurement.facade.building.error_pct must be 6.4" in error["detail"]
    # The domain's own refusal still comes first, with its words.
    error = await refused({**good, "walls_ft": 50.0})
    assert error["type"] == "correction_value"
    assert "shorter than half of all its walls together" in error["detail"]


async def test_the_engineers_own_building_needs_no_shell_and_an_unconfirmed_pin_offers_none(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    typed = {"walls_ft": 172.0, "height_ft": 9.8, "from": "the plan, sheet A-2"}
    body = on_photo(targets["photo"], facade={"building": typed})
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 202, response.text
    other = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    await with_shell(sessionmaker, other, confirmed=False)
    got = (await facade_api.get("alice", f"/v1/studies/{other}/property/public")).json()
    assert got["lidar"]["shell"]["building_walls"] is None
    # A newer gather that failed after storing a shell is the one this route shows, and it is
    # not the shell the study's drafts use: its walls are not offered under its name.
    third = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    first = await with_shell(sessionmaker, third)
    path = f"/v1/studies/{third}/property/public"
    shown = (await facade_api.get("alice", path)).json()
    assert shown["gather"]["id"] == first
    assert shown["lidar"]["shell"]["building_walls"]["gather_id"] == first
    async with session_scope(sessionmaker) as session:
        done = await session.get(GeoGather, uuid.UUID(first))
        assert done is not None
        session.add(
            GeoGather(
                study_id=uuid.UUID(third),
                status="failed",
                pin_version=1,
                lat=LAT,
                lon=LON,
                created_at=datetime.now(UTC) + timedelta(minutes=5),
                lidar=done.lidar,
            )
        )
    shown = (await facade_api.get("alice", path)).json()
    assert shown["gather"]["id"] != first and shown["gather"]["status"] == "failed"
    assert shown["lidar"]["shell"]["building_walls"] is None
