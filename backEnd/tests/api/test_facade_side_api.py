"""A wall photo sized by its side on the real app and database (EVAL_REPORT 186;
docs/api/OVERRIDES.md 4.1 ``facade.side`` and ``facade.other_walls``).

With ``GEO_FACADE`` the public records answer offers each side of the study's lidar shell as a
ruler (``lidar.shell.sides[].ruler``); sent back as ``facade.side`` it is accepted and stored as
sent. The route refuses a side under the shell's name whose numbers are not the shell's, a side
of another gather or of a study with no shell, a tie by group name the photo's group does not
make, and a second wall on a photo that is not the study's; nothing is written on a refusal.
While the setting is off nothing is offered."""

from __future__ import annotations

import copy
import math
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_decisions import assert_nothing_written, study_at
from test_facade_measurement_api import LAT, LON, on_photo, reject, with_shell
from test_photo_walls_api import add_capture

from basis.db.enums import Stage
from basis.db.models import Correction, PhotoRoom, Room
from basis.db.session import session_scope
from basis.domain import traced
from basis.geo.geometry import from_mercator, to_mercator
from basis.storage import LocalStorage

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


def lonlat(east_m: float, north_m: float) -> tuple[float, float]:
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    return from_mercator(cx + east_m / k, cy + north_m / k)


async def group(
    sessionmaker: async_sessionmaker[AsyncSession],
    sid: str,
    photo: str,
    name: str,
    room_type: str = "exterior",
) -> None:
    """Put the photo in a photo group of the study's revision 2 named ``name``."""
    async with session_scope(sessionmaker) as session:
        room = Room(
            study_id=uuid.UUID(sid), revision=2, name=name, room_type=room_type, source="model"
        )
        session.add(room)
        await session.flush()
        session.add(
            PhotoRoom(
                study_id=uuid.UUID(sid),
                document_id=uuid.UUID(photo),
                room_id=room.id,
                revision=2,
            )
        )


async def rulers(api: Api, sid: str) -> dict[str, Any]:
    got = (await api.get("alice", f"/v1/studies/{sid}/property/public")).json()
    return {s["side"]: s["ruler"] for s in got["lidar"]["shell"]["sides"]}


def sized(photo: str, ruler: dict[str, Any], tied_by: str, **facade: Any) -> dict[str, Any]:
    value = on_photo(photo)
    del value["facade"]["wall_length_ft"], value["facade"]["wall_length_from"]
    value["facade"]["side"] = {**ruler, "tied_by": tied_by}
    value["facade"].update(facade)
    return copy.deepcopy(value)


async def test_each_side_is_offered_and_a_photo_sized_by_it_is_stored_as_sent(
    facade_api: Api, api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    gid = await with_shell(sessionmaker, sid)
    off = await rulers(api, sid)
    assert set(off.values()) == {None}
    offered = await rulers(facade_api, sid)
    south = offered["south"]
    assert south["gather_id"] == gid and south["side"] == "south"
    assert south["width_ft"] == pytest.approx(16 / 0.3048, rel=0.005)
    assert south["height_ft"] == pytest.approx(3.0 / 0.3048, abs=0.005)
    assert offered["east"]["width_ft"] == pytest.approx(10 / 0.3048, rel=0.005)
    # The test gather stored no flight dates: the survey's year, known by its name.
    assert south["captured"]["precision"] == "year" and south["captured"]["how"] == "name"
    await group(sessionmaker, sid, targets["photo"], "South Elevation")
    body = sized(targets["photo"], south, "compass word")
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": body}
    # The synthetic wall is 12 m long and 3.2 m high; the side is 16 m at a 3 m eave, so the
    # photo is not the whole side: sized by the height, kept and flagged.
    got = traced.measure(row.after["measurement"])
    assert got.facade is not None and got.facade["side"]["whole_side"] is False
    assert traced.side_disagrees(got)


async def test_a_side_that_is_not_the_shells_is_422_and_nothing_is_written(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    photo = targets["photo"]

    async def refused(body: dict[str, Any]) -> dict[str, Any]:
        response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
        assert response.status_code == 422, response.text
        [error] = response.json()["errors"]
        await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
        return dict(error)

    planted = {
        "side": "west",
        "width_ft": 32.8,
        "height_ft": 9.84,
        "from": "the lidar shell",
        "gather_id": str(uuid.uuid4()),
    }
    # No shell: a side under a gather's name has nothing to be checked against.
    error = await refused(sized(photo, planted, "engineer"))
    assert error["type"] == "correction_target"
    assert "the study has no building shell to take the side from" in error["detail"]
    gid = await with_shell(sessionmaker, sid)
    offered = await rulers(facade_api, sid)
    west = offered["west"]
    error = await refused(sized(photo, {**west, "gather_id": planted["gather_id"]}, "engineer"))
    assert error["type"] == "correction_target" and gid in error["detail"]
    # Planted: the sender's own width, height or date under the shell's name.
    for key, value in (
        ("width_ft", west["width_ft"] + 1),
        ("height_ft", west["height_ft"] * 2),
        ("captured", {**west["captured"], "start": "2015-01-01"}),
    ):
        error = await refused(sized(photo, {**west, key: value}, "engineer"))
        assert error["type"] == "correction_value", error
        assert f"measurement.facade.side.{key} must be" in error["detail"]
    # A side the shell does not have (a rotated outline would have one; this has four).
    error = await refused(sized(photo, {**west, "side": "up"}, "engineer"))
    assert "measurement.facade.side.side must be north" in error["detail"]


async def test_a_tie_by_name_must_be_the_photos_group(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    photo = targets["photo"]
    await with_shell(sessionmaker, sid)
    offered = await rulers(facade_api, sid)

    async def answer(body: dict[str, Any]) -> httpx.Response:
        return await reject(facade_api, sid, targets["asset"], {"measurement": body})

    # The photo is in no outside group: a tie by name has nothing to tie.
    response = await answer(sized(photo, offered["north"], "compass word"))
    assert response.status_code == 422
    assert "is in no outside photo group" in response.json()["errors"][0]["detail"]
    await group(sessionmaker, sid, photo, "Property Front")
    # No street picture: a relative word ties no side.
    response = await answer(sized(photo, offered["south"], "street side"))
    assert response.status_code == 422
    assert "ties to no side" in response.json()["errors"][0]["detail"]
    # The camera south of the house: the front is the south side; left is the west.
    await add_capture(sessionmaker, seed, sid, lonlat(0.0, -25.0), date(2023, 5, 2))
    response = await answer(sized(photo, offered["north"], "street side"))
    assert response.status_code == 422
    detail = response.json()["errors"][0]["detail"]
    assert "the photo's group 'Property Front' ties to the south side, not the north" in detail
    response = await answer(sized(photo, offered["south"], "compass word"))
    assert response.status_code == 422
    assert "tied_by must be street side" in response.json()["errors"][0]["detail"]
    # The engineer's own choice is not checked against the group.
    response = await answer(sized(photo, offered["north"], "engineer"))
    assert response.status_code == 202, response.text


async def test_a_second_wall_on_a_photo_that_is_not_the_studys_is_422(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    photo = targets["photo"]
    await with_shell(sessionmaker, sid)
    offered = await rulers(facade_api, sid)
    path = f"/v1/studies/{sid}/property/public"
    walls = (await facade_api.get("alice", path)).json()["lidar"]["shell"]["building_walls"]
    building = {k: v for k, v in walls.items() if k != "gross_sf"}
    second = sized(photo, offered["east"], "engineer")["facade"]
    second.pop("building", None)
    second |= {
        "image": {"source": "Photo side.jpg", "document_id": str(uuid.uuid4())},
        "view": {"kind": "document", "id": photo, "width": 1024, "height": 768},
    }
    body = sized(photo, offered["south"], "engineer", building=building, other_walls=[second])
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    assert error["type"] == "correction_target"
    assert "measurement.facade.other_walls[0].image.document_id" in error["detail"]
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
    # The same wall on the study's own photo is accepted: two sides, one row.
    body["facade"]["other_walls"][0]["image"]["document_id"] = photo
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 202, response.text
    got = traced.measure(body)
    assert got.facade is not None and got.facade["building"]["walls_measured"] == 2
