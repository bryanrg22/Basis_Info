"""Saved street-level views over HTTP (docs/api/PROPERTY_CAPTURE.md "Looking around",
EVAL_REPORT 126), on the real app and database:

* ``GET /v1/capabilities`` says ``street_view`` (with its key) only while ``STREET_VIEW_PANEL``
  is on and ``STREET_VIEW_BROWSER_KEY`` is set; off, both are false/null and ``POST`` is 409
  ``street-view-off`` (BASIS-CAPTURE-022), while saved views stay readable and removable;
* ``POST`` saves the panorama id, direction, zoom and the trimmed note (201), records
  ``property.street_view_saved``; a visitor's photo sphere id is 422 (BASIS-CAPTURE-024);
  out-of-range numbers and ids with other characters are 422 before anything is written;
* the per-study limit is 409 ``street-view-limit`` (BASIS-CAPTURE-023), and two saves racing
  for the last place take turns on the lock, so exactly one wins (made real with
  ``pg_locks``, not timing);
* ``DELETE`` removes one, answers the rest, records ``property.street_view_removed`` with the
  removed view as ``before``; another study's view is 404;
* a viewer reads but cannot save or remove; the row is never updated (trigger);
* a view saved for a row (EVAL_REPORT 127) carries the component ``label``: any label of the
  study's components, in any revision, is saved, listed and recorded; a label no component of
  this study carries (another study's included) is 422 ``street-view-label-unknown``
  (BASIS-CAPTURE-025), a malformed one is 422, and nothing is written; a view without a label
  is ``label: null`` as before.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, build_api_app
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.db.enums import OrgRole
from basis.db.models import Component, SavedStreetView, StudyEvent
from basis.db.repositories.property import (
    PropertyRepository,
    StreetViewDocument,
    StreetViewLimitError,
)
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

KEY = "AIzaTestBrowserKey_0123456789abcdefghijk"
PANO = "tu510ie_z4ptBZYo2BGEJg"


def view(**over: Any) -> dict[str, Any]:
    return {"pano_id": PANO, "heading_deg": 212.5, "pitch_deg": 4.0, "zoom": 1.0, **over}


async def client_for(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    **settings: Any,
) -> httpx.AsyncClient:
    app = build_api_app(api_settings(database_url, **settings), sessionmaker, storage, verifier)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL)


@pytest.fixture
async def on(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    async with await client_for(
        database_url,
        sessionmaker,
        storage,
        verifier,
        street_view_panel=True,
        street_view_browser_key=KEY,
        street_view_max_saved=3,
    ) as client:
        yield Api(client)


def path(sid: str, view_id: str | None = None) -> str:
    base = f"/v1/studies/{sid}/property/street-views"
    return base if view_id is None else f"{base}/{view_id}"


async def events(sessionmaker: async_sessionmaker[AsyncSession], sid: str) -> list[StudyEvent]:
    async with session_scope(sessionmaker) as session:
        rows = await session.scalars(
            select(StudyEvent)
            .where(StudyEvent.study_id == uuid.UUID(sid))
            .where(StudyEvent.event_type.like("property.street_view_%"))
            .order_by(StudyEvent.seq)
        )
        return list(rows.all())


async def test_capabilities_carry_the_key_only_while_on(
    on: Api,
    api: Api,
    seed: Seed,
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
) -> None:
    await seed.user("alice")
    body = (await on.get("alice", "/v1/capabilities")).json()
    assert (body["street_view"], body["street_view_key"]) == (True, KEY)
    off = (await api.get("alice", "/v1/capabilities")).json()
    assert (off["street_view"], off["street_view_key"]) == (False, None)
    # The setting on without a key is still off: the page could not load the viewer.
    async with await client_for(
        database_url, sessionmaker, storage, verifier, street_view_panel=True
    ) as client:
        keyless = await Api(client).get("alice", "/v1/capabilities")
        assert (keyless.json()["street_view"], keyless.json()["street_view_key"]) == (False, None)
        sid = (await Api(client).create_study("alice"))["id"]
        refused = await Api(client).post("alice", path(sid), view())
        assert refused.status_code == 409 and refused.json()["code"] == E.STREET_VIEW_OFF


async def test_save_list_and_remove(
    on: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    empty = await on.get("alice", path(sid))
    assert empty.json() == {"items": [], "limit": 3, "enabled": True}
    saved = await on.post("alice", path(sid), view(note="  The front porch and steps  "))
    assert saved.status_code == 201, saved.text
    first = saved.json()
    assert first["pano_id"] == PANO and first["heading_deg"] == 212.5
    assert first["note"] == "The front porch and steps"  # trimmed after validation
    second = (await on.post("alice", path(sid), view(heading_deg=0, pitch_deg=-90))).json()
    listed = (await on.get("alice", path(sid))).json()["items"]
    assert [v["id"] for v in listed] == [first["id"], second["id"]]  # oldest first
    left = await on.delete("alice", path(sid, first["id"]))
    assert left.status_code == 200 and [v["id"] for v in left.json()["items"]] == [second["id"]]
    gone = await on.delete("alice", path(sid, first["id"]))
    assert gone.status_code == 404
    recorded = await events(sessionmaker, sid)
    assert [e.event_type for e in recorded] == [
        "property.street_view_saved",
        "property.street_view_saved",
        "property.street_view_removed",
    ]
    assert recorded[2].before is not None and recorded[2].before["note"] == first["note"]
    assert recorded[2].entity_id == uuid.UUID(first["id"])


@pytest.mark.parametrize(
    "body",
    [
        view(heading_deg=360),
        view(heading_deg=-0.5),
        view(pitch_deg=90.5),
        view(zoom=5.5),
        view(zoom=-1),
        view(pano_id=""),
        view(pano_id="abc def"),
        view(pano_id="abc/../x"),
        view(pano_id="a" * 201),
        view(note="two\nlines"),
        view(note="   "),
        view(note="x" * 301),
        {"pano_id": PANO, "heading_deg": 10, "pitch_deg": 0},
    ],
)
async def test_bad_views_are_422_and_write_nothing(
    on: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession], body: dict[str, Any]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    response = await on.post("alice", path(sid), body)
    assert response.status_code == 422, response.text
    assert (await on.get("alice", path(sid))).json()["items"] == []


@pytest.mark.parametrize(
    "pano",
    [
        "CIHM0ogKEICAgICE7ZqT0gE",
        "AF1QipN3x_example-photo-sphere",
        # EVAL_REPORT 145.3: a visitor's id no prefix names, refused by its shape
        "CIABIhAlMF5MWkOFG4uKRW_e9Nku",
    ],
)
async def test_a_visitors_photo_sphere_is_refused(on: Api, seed: Seed, pano: str) -> None:
    sid = (await on.create_study("alice"))["id"]
    response = await on.post("alice", path(sid), view(pano_id=pano))
    assert response.status_code == 422
    assert response.json()["code"] == E.STREET_VIEW_VISITOR_PHOTO


async def test_the_limit_and_turning_off(
    on: Api,
    api: Api,
    seed: Seed,
) -> None:
    sid = (await on.create_study("alice"))["id"]
    ids = [(await on.post("alice", path(sid), view(zoom=z))).json()["id"] for z in (0, 1, 2)]
    full = await on.post("alice", path(sid), view())
    assert full.status_code == 409 and full.json()["code"] == E.STREET_VIEW_LIMIT
    # Another study has its own count.
    other = (await on.create_study("alice", "14 Main St"))["id"]
    assert (await on.post("alice", path(other), view())).status_code == 201
    # The same database with the viewer off: reads and removals still work, saves do not.
    listed = await api.get("alice", path(sid))
    assert listed.json()["enabled"] is False and len(listed.json()["items"]) == 3
    assert (await api.post("alice", path(sid), view())).json()["code"] == E.STREET_VIEW_OFF
    assert (await api.delete("alice", path(sid, ids[0]))).status_code == 200
    # Another study's view is not this study's.
    assert (await on.delete("alice", path(other, ids[1]))).status_code == 404


async def test_a_viewer_reads_but_does_not_save_or_remove(on: Api, seed: Seed) -> None:
    study = await on.create_study("alice")
    sid = study["id"]
    await seed.member(uuid.UUID(study["org_id"]), "vera", OrgRole.VIEWER)
    saved = (await on.post("alice", path(sid), view())).json()
    assert len((await on.get("vera", path(sid))).json()["items"]) == 1
    assert (await on.post("vera", path(sid), view())).status_code == 403
    assert (await on.delete("vera", path(sid, saved["id"]))).status_code == 403
    # Someone outside the firm does not see the study at all.
    await seed.user("mallory")
    assert (await on.get("mallory", path(sid))).status_code == 404


async def test_a_saved_view_is_never_updated(
    on: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    assert (await on.post("alice", path(sid), view())).status_code == 201
    with pytest.raises(DBAPIError) as caught:
        async with session_scope(sessionmaker) as session:
            await session.execute(text("UPDATE saved_street_views SET zoom = 2"))
    assert isinstance(caught.value.orig.__cause__, asyncpg.exceptions.RestrictViolationError)


async def test_two_saves_for_the_last_place_take_turns(
    on: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """The first save holds the study's lock with its row written but not committed; the
    second is seen waiting on the lock in ``pg_locks`` before the first commits, and then
    reads the committed count and is refused. Without the lock both would read one free
    place and both would save."""
    sid = uuid.UUID((await on.create_study("alice"))["id"])
    user = await seed.user("alice")
    for zoom in (0, 1):
        assert (await on.post("alice", path(str(sid)), view(zoom=zoom))).status_code == 201
    doc = StreetViewDocument(PANO, 10.0, 0.0, 1.0, None)

    async with sessionmaker() as first:
        first_pid = await first.scalar(text("SELECT pg_backend_pid()"))
        await PropertyRepository(first).save_street_view(sid, doc, user_id=user.id, limit=3)

        async def second_save() -> None:
            async with session_scope(sessionmaker) as second:
                await second.execute(text("SELECT 1"))
                await PropertyRepository(second).save_street_view(
                    sid, doc, user_id=user.id, limit=3
                )

        racing = asyncio.create_task(second_save())
        async with sessionmaker() as watcher:
            for _ in range(500):
                waiting = await watcher.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                        "AND NOT granted AND pid <> :pid"
                    ),
                    {"pid": first_pid},
                )
                if waiting:
                    break
                assert not racing.done(), "the second save finished without waiting"
                await asyncio.sleep(0.01)
            else:
                pytest.fail("the second save never waited on the lock")
        await first.commit()
        with pytest.raises(StreetViewLimitError):
            await racing
    async with session_scope(sessionmaker) as session:
        count = len(
            (
                await session.scalars(
                    select(SavedStreetView).where(SavedStreetView.study_id == sid)
                )
            ).all()
        )
    assert count == 3


# ---------------------------------------------------------------- a view saved for a row


async def add_component(
    sessionmaker: async_sessionmaker[AsyncSession], sid: str, label: str, revision: int = 1
) -> None:
    async with session_scope(sessionmaker) as session:
        session.add(Component(study_id=uuid.UUID(sid), revision=revision, label=label))


async def test_a_view_saved_for_a_row_carries_its_label(
    on: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    other = (await on.create_study("alice"))["id"]
    # The label of an earlier revision's component counts: the row keeps its label.
    await add_component(sessionmaker, sid, "driveway", revision=1)
    await add_component(sessionmaker, sid, "fence", revision=2)
    await add_component(sessionmaker, other, "shed")
    plain = (await on.post("alice", path(sid), view())).json()
    assert plain["label"] is None  # the Property page's save, unchanged
    saved = await on.post("alice", path(sid), view(label="driveway", note="Concrete, two cars"))
    assert saved.status_code == 201, saved.text
    assert saved.json()["label"] == "driveway"
    assert (await on.post("alice", path(sid), view(label="fence"))).status_code == 201
    listed = (await on.get("alice", path(sid))).json()["items"]
    assert [v["label"] for v in listed] == [None, "driveway", "fence"]
    recorded = await events(sessionmaker, sid)
    assert [e.after["label"] for e in recorded if e.after] == [None, "driveway", "fence"]
    removed = await on.delete("alice", path(sid, saved.json()["id"]))
    assert removed.status_code == 200
    last = (await events(sessionmaker, sid))[-1]
    assert last.before is not None and last.before["label"] == "driveway"


@pytest.mark.parametrize(
    ("label", "code"),
    [
        ("shed", E.STREET_VIEW_LABEL_UNKNOWN),  # another study's label
        ("Driveway", E.STREET_VIEW_LABEL_UNKNOWN),  # labels are exact
        ("driveway ", E.STREET_VIEW_LABEL_UNKNOWN),  # nothing is trimmed into a match
        ("", None),
        ("   ", None),
        ("two\nlines", None),
        ("x" * 201, None),
    ],
)
async def test_a_label_no_component_carries_is_422_and_writes_nothing(
    on: Api,
    seed: Seed,
    sessionmaker: async_sessionmaker[AsyncSession],
    label: str,
    code: str | None,
) -> None:
    sid = (await on.create_study("alice"))["id"]
    other = (await on.create_study("alice"))["id"]
    await add_component(sessionmaker, sid, "driveway")
    await add_component(sessionmaker, other, "shed")
    response = await on.post("alice", path(sid), view(label=label))
    assert response.status_code == 422, response.text
    if code is not None:
        assert response.json()["code"] == code
    assert (await on.get("alice", path(sid))).json()["items"] == []
    assert await events(sessionmaker, sid) == []


async def test_the_label_check_does_not_outrank_the_off_switch_or_the_visitor_photo(
    on: Api, api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    # Off: 409 whatever the label (the app does not offer the viewer).
    off = await api.post("alice", path(sid), view(label="nothing"))
    assert off.status_code == 409 and off.json()["code"] == E.STREET_VIEW_OFF
    visitor = await on.post("alice", path(sid), view(pano_id="AF1QipXYZ", label="nothing"))
    assert visitor.status_code == 422
    assert visitor.json()["code"] == E.STREET_VIEW_VISITOR_PHOTO
    # The limit counts labelled and plain views together (3 in this app).
    await add_component(sessionmaker, sid, "driveway")
    for label in (None, "driveway", "driveway"):
        body = view() if label is None else view(label=label)
        assert (await on.post("alice", path(sid), body)).status_code == 201
    full = await on.post("alice", path(sid), view(label="driveway"))
    assert full.status_code == 409 and full.json()["code"] == E.STREET_VIEW_LIMIT
