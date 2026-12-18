"""A wall photo sized without its lens on the real app and database (EVAL_REPORT 187;
docs/api/OVERRIDES.md 4.1 ``facade.no_lens``).

``GEO_FACADE_NO_LENS`` off (the default): ``GET /v1/capabilities`` says ``facade_no_lens:
false`` and a facade carrying ``no_lens`` is refused with a 422 at ``after``, nothing written;
the same body without it is refused as it always was (``BASIS-GEO-024``). On: the capability is
true, the body is accepted and stored as sent, with the study's own lidar side as the ruler (the
route's side check still holds), and a photo too far from square-on is refused with
``BASIS-GEO-039``."""

from __future__ import annotations

import copy
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_decisions import assert_nothing_written, study_at
from test_facade_measurement_api import on_photo, reject, with_shell
from test_facade_side_api import group, rulers

from basis.db.enums import Stage
from basis.db.models import Correction
from basis.storage import LocalStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "domain"))
from test_traced_facade import photographed  # noqa: E402

pytestmark = pytest.mark.integration

OFF = (
    "sizing a wall photo without its lens is turned off on this deployment (GET "
    "/v1/capabilities facade_no_lens)"
)


def _app(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    **settings: Any,
) -> Any:
    return build_api_app(
        api_settings(database_url, geo_facade=True, **settings), sessionmaker, storage, verifier
    )


@pytest.fixture
async def facade_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    app = _app(database_url, sessionmaker, storage, verifier)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


@pytest.fixture
async def no_lens_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    app = _app(database_url, sessionmaker, storage, verifier, geo_facade_no_lens=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


def lensless(photo: str, ruler: dict[str, Any], *, yaw: float = 2.0) -> dict[str, Any]:
    """The test shell's 16 m south wall photographed level and nearly square-on, no lens in the
    file, sized by the south side with ``no_lens``."""
    value = on_photo(photo)
    wall, openings = photographed(yaw=yaw, pitch=0.0, distance=14.0, hfov=70.0)
    f = value["facade"]
    del f["wall_length_ft"], f["wall_length_from"], f["lens"]
    f.update(
        {
            "wall": wall,
            "openings": openings,
            "side": {**ruler, "tied_by": "compass word"},
            "no_lens": "v1",
        }
    )
    return copy.deepcopy(value)


async def test_off_says_so_and_refuses_no_lens_writing_nothing(
    facade_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    caps = (await facade_api.get("alice", "/v1/capabilities")).json()
    assert (caps["facade_measure"], caps["facade_no_lens"]) == (True, False)
    sid = await study_at(facade_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    await with_shell(sessionmaker, sid)
    south = (await rulers(facade_api, sid))["south"]
    await group(sessionmaker, sid, targets["photo"], "South Elevation")
    body = lensless(targets["photo"], south)
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    assert error["type"] == "correction_value" and error["detail"] == OFF
    assert error["loc"] == ["body", "corrections", 0, "after"]
    # Without no_lens the same level photo is refused as it always was.
    del body["facade"]["no_lens"]
    response = await reject(facade_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    assert "BASIS-GEO-024" in error["detail"]
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)


async def test_on_a_level_photo_without_a_lens_is_accepted_and_stored_as_sent(
    no_lens_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    caps = (await no_lens_api.get("alice", "/v1/capabilities")).json()
    assert caps["facade_no_lens"] is True
    sid = await study_at(no_lens_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    await with_shell(sessionmaker, sid)
    south = (await rulers(no_lens_api, sid))["south"]
    await group(sessionmaker, sid, targets["photo"], "South Elevation")
    body = lensless(targets["photo"], south)
    response = await reject(no_lens_api, sid, targets["asset"], {"measurement": body})
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": body}


async def test_on_the_route_still_checks_the_side_and_the_bound(
    no_lens_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(no_lens_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    await with_shell(sessionmaker, sid)
    south = (await rulers(no_lens_api, sid))["south"]
    await group(sessionmaker, sid, targets["photo"], "South Elevation")
    # A side whose height is not the shell's: the ruler check, lens or not.
    wrong = lensless(targets["photo"], {**south, "height_ft": south["height_ft"] + 1})
    response = await reject(no_lens_api, sid, targets["asset"], {"measurement": wrong})
    assert response.status_code == 422, response.text
    # A photo too far from square-on to size without its lens.
    oblique = lensless(targets["photo"], south, yaw=30.0)
    response = await reject(no_lens_api, sid, targets["asset"], {"measurement": oblique})
    assert response.status_code == 422, response.text
    [error] = response.json()["errors"]
    assert "BASIS-GEO-039" in error["detail"]
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
