"""A traced measurement on a raised plane on the decision and draft routes (docs/api/OVERRIDES.md
section 4.2, EVAL_REPORT 128.1 and 129.4): refused with a 422 at ``after`` while
``MEASURE_RAISED_PLANE`` is off (an original's plane included; nothing is written, and the
same body without the plane still works); accepted and stored as sent while it is on, a bad
plane refused in plain words; a gate draft checked the same way both ways; ``GET
/v1/capabilities`` reports ``raised_measure`` both ways, and false when tracing is off."""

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
from test_decisions import assert_nothing_written, decision, study_at

from basis.db.enums import Stage
from basis.db.models import Correction
from basis.storage import LocalStorage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "domain"))
from test_traced_raised import line, raised  # noqa: E402

pytestmark = pytest.mark.integration

OFF = "raised-plane measurements are turned off on this deployment"


async def _client(app: Any) -> AsyncIterator[Api]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


@pytest.fixture
async def raised_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    settings = api_settings(database_url, measure_raised_plane=True)
    async for api in _client(build_api_app(settings, sessionmaker, storage, verifier)):
        yield api


@pytest.fixture
async def untraced_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    settings = api_settings(database_url, measure_raised_plane=True, traced_measurement=False)
    async for api in _client(build_api_app(settings, sessionmaker, storage, verifier)):
        yield api


def asset(target: str, after: dict[str, Any]) -> dict[str, Any]:
    return {"entity_type": "asset", "entity_id": target, "after": after, "reason": None}


async def reject(api: Api, sid: str, target: str, measurement: dict[str, Any]) -> httpx.Response:
    return await api.post(
        "alice",
        f"/v1/studies/{sid}/decisions",
        decision(
            "assets_review", 2, "reject", corrections=[asset(target, {"measurement": measurement})]
        ),
    )


async def test_capabilities_report_the_setting_both_ways(
    api: Api, raised_api: Api, untraced_api: Api
) -> None:
    assert (await api.get("alice", "/v1/capabilities")).json()["raised_measure"] is False
    assert (await raised_api.get("alice", "/v1/capabilities")).json()["raised_measure"] is True
    # Tracing off turns it off too, as facade_measure.
    caps = (await untraced_api.get("alice", "/v1/capabilities")).json()
    assert (caps["raised_measure"], caps["traced_measurement"]) == (False, False)


async def test_off_refuses_a_plane_and_an_originals_and_writes_nothing(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    for body in (line(raised=raised()), line(original=line(raised=raised()))):
        response = await reject(api, sid, targets["asset"], body)
        assert response.status_code == 422, response.text
        [error] = response.json()["errors"]
        assert error["type"] == "correction_value" and error["detail"].startswith(OFF)
        assert error["loc"] == ["body", "corrections", 0, "after"]
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)
    # The same body on the ground is accepted as before.
    response = await reject(api, sid, targets["asset"], line())
    assert response.status_code == 202, response.text


async def test_on_accepts_a_plane_and_stores_it_as_sent(
    raised_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(raised_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    draft = line(drawn_by="model:sam3@roof-v1", verified=False, raised=raised(5.6, 165.3))
    edit = line(drawn_by="engineer", verified=True, original=draft, raised=raised())
    sent = copy.deepcopy(edit)
    response = await reject(raised_api, sid, targets["asset"], edit)
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        [row] = (await session.scalars(select(Correction))).all()
    assert row.after == {"measurement": sent}


async def test_on_refuses_a_bad_plane_in_plain_words(
    raised_api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await study_at(raised_api, seed, Stage.ASSETS_REVIEW, revision=2)
    targets = await seed.outputs(sid, revision=2)
    public = line(raised=raised(), view={"kind": "public", "id": "naip-2022"})
    for bad, says in (
        (line(raised=raised(camera=2)), "measurement.raised.height_m must be below camera_m"),
        (line(raised={**raised(), "tilt": 0}), "measurement.raised has unknown keys: tilt"),
        (public, "measurement.raised needs a view of kind capture"),
    ):
        response = await reject(raised_api, sid, targets["asset"], bad)
        assert response.status_code == 422, response.text
        [error] = response.json()["errors"]
        assert error["type"] == "correction_value" and says in error["detail"], error
    await assert_nothing_written(sessionmaker, sid, Stage.ASSETS_REVIEW, 2)


async def test_a_draft_is_checked_as_a_decision_is(api: Api, raised_api: Api, seed: Seed) -> None:
    headers = {"Authorization": "Bearer uid:alice"}
    for client, status in ((api, 422), (raised_api, 200)):
        sid = await study_at(client, seed, Stage.ASSETS_REVIEW, revision=2)
        targets = await seed.outputs(sid, revision=2)
        body = {
            "revision": 2,
            "corrections": [asset(targets["asset"], {"measurement": line(raised=raised())})],
        }
        url = f"/v1/studies/{sid}/drafts/assets_review"
        response = await client.client.put(url, json=body, headers=headers)
        assert response.status_code == status, response.text
        if status == 422:
            assert response.json()["errors"][0]["detail"].startswith(OFF)
        else:
            after = response.json()["draft"]["corrections"][0]["after"]
            assert after == {"measurement": line(raised=raised())}
