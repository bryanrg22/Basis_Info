"""Property pictures over HTTP (docs/api/PROPERTY_CAPTURE.md, EVAL_REPORT 98), on the real app
and database with a fake workflow starter:

* the pin: ``GET`` answers ``pin: null`` with ``ETag "0"``; ``PUT`` writes it whole with
  ``If-Match`` (412 BASIS-CAPTURE-016 with the current tag when stale), refuses half a point
  or a confirmation without one (422), records ``property.pin_set`` on the timeline, and a
  viewer may read but not write;
* ``POST .../captures``: 409 capture-off while ``PROPERTY_CAPTURE`` is off; 422
  capture-no-address without a pin; 202 queued with the workflow started once; 409
  capture-in-progress while one is active; 200 with the recent capture of the same pin; a
  start that fails is 503 BASIS-CAPTURE-017 and leaves the capture failed, not queued;
* a view's image is served with its sha256 as ``ETag`` and 304 on ``If-None-Match``;
  ``stale`` marks views of an earlier pin;
* EVAL_REPORT 99: a capture answers its views' imagery date (text and date), how it was read,
  the leaf label and green share, a street view's camera point, the capture's notes, and
  ``measure_on``, the newest leaf-off top-down view;
* ``GET /v1/ops/capture-incidents`` is operators only; ``GET /v1/ops/health`` carries the
  ``property_capture`` member; ``GET /v1/capabilities`` says ``property_capture``.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed, api_settings, bearer, build_api_app
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.capture.starter import CaptureStartError
from basis.db.models import CaptureIncident, CaptureView, PropertyCapture, PropertyPin, StudyEvent
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

OPERATOR = "ops-admin"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


class FakeStarter:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.fail = False

    async def start(self, capture_id: str) -> str:
        if self.fail:
            raise CaptureStartError("down")
        self.started.append(capture_id)
        return f"property-capture-{capture_id}"


@pytest.fixture
def starter() -> FakeStarter:
    return FakeStarter()


def app_with(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    starter: FakeStarter,
    **settings: Any,
) -> FastAPI:
    app = build_api_app(
        api_settings(database_url, ops_operator_uids=(OPERATOR,), **settings),
        sessionmaker,
        storage,
        verifier,
    )
    app.state.capture_starter = starter
    return app


@pytest.fixture
async def on(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    starter: FakeStarter,
) -> AsyncIterator[Api]:
    app = app_with(database_url, sessionmaker, storage, verifier, starter, property_capture=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


@pytest.fixture
async def off_api(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    starter: FakeStarter,
) -> AsyncIterator[Api]:
    """A deployment that runs no capture worker: ``PROPERTY_CAPTURE=false`` (EVAL_REPORT 194)."""
    app = app_with(database_url, sessionmaker, storage, verifier, starter, property_capture=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=BASE_URL
    ) as client:
        yield Api(client)


async def put_pin(api: Api, uid: str, sid: str, body: dict[str, Any], **headers: str) -> Any:
    return await api.client.put(
        f"/v1/studies/{sid}/property/pin",
        json=body,
        headers={**bearer(uid), "Idempotency-Key": str(uuid.uuid4()), **headers},
    )


def view_row(sid: str, capture_id: str, *, lat: float, lon: float) -> CaptureView:
    """A stored top-down view of a capture, taken at ``lat``/``lon``."""
    return CaptureView(
        study_id=uuid.UUID(sid),
        capture_id=uuid.UUID(capture_id),
        pin_version=1,
        kind="aerial",
        label="aerial-close",
        lat=lat,
        lon=lon,
        ground_alt_m=250,
        range_m=120,
        fov_deg=35,
        heading_deg=0,
        tilt_deg=0,
        pixel_size_m=0.084,
        width=1440,
        height=900,
        uri=f"gs://test-bucket/studies/{sid}/captures/{capture_id}/aerial-close.png",
        sha256="b" * 64,
        bytes=1,
        source="Aerial imagery",
        captured_at=datetime.now(UTC),
    )


async def test_the_pin_is_versioned_and_whole(on: Api, seed: Seed) -> None:
    sid = (await on.create_study("alice"))["id"]
    empty = await on.get("alice", f"/v1/studies/{sid}/property")
    assert empty.status_code == 200 and empty.headers["ETag"] == '"0"'
    assert empty.json() == {"pin": None, "capture": None, "enabled": True}
    first = await put_pin(
        on, "alice", sid, {"address": "1 Main St, Anytown, IA"}, **{"If-Match": '"0"'}
    )
    assert first.status_code == 200, first.text
    assert first.headers["ETag"] == '"1"' and first.json()["source"] == "engineer"
    stale = await put_pin(on, "alice", sid, {"address": "2 Main St"}, **{"If-Match": '"0"'})
    assert stale.status_code == 412 and stale.json()["code"] == E.CAPTURE_PIN_PRECONDITION_FAILED
    assert stale.headers["ETag"] == '"1"'
    half = await put_pin(on, "alice", sid, {"address": "x", "lat": 43.8})
    assert half.status_code == 422
    unconfirmable = await put_pin(on, "alice", sid, {"address": "x", "confirmed": True})
    assert unconfirmable.status_code == 422
    confirmed = await put_pin(
        on,
        "alice",
        sid,
        {"address": "1 Main St", "lat": 41.60, "lon": -93.60, "confirmed": True},
        **{"If-Match": '"1"'},
    )
    body = confirmed.json()
    assert (body["confirmed"], body["version"], body["source"]) == (True, 2, "engineer")
    same = await put_pin(
        on, "alice", sid, {"address": "1 Main St", "lat": 41.60, "lon": -93.60, "confirmed": True}
    )
    assert same.json()["version"] == 2  # nothing changed, nothing written


@pytest.mark.regression
@pytest.mark.parametrize(
    "address",
    ["\u00b0\x00\u00c5", "a\x00b", "1 Main St\nApt 2", "   ", "\t"],
)
async def test_an_address_with_nul_or_control_characters_is_422_not_500(
    on: Api, seed: Seed, address: str
) -> None:
    """The Schemathesis contract test (2026-11-26) sent an address with NUL: PostgreSQL text
    refuses it and the route answered 500. An address is one line of visible text."""
    sid = (await on.create_study("alice"))["id"]
    response = await put_pin(on, "alice", sid, {"address": address, "lat": 0.0003, "lon": 0.85})
    assert response.status_code == 422, response.text
    fine = await put_pin(on, "alice", sid, {"address": "1 Main St, Anytown, IA"})
    assert fine.status_code == 200, fine.text


async def test_starting_a_capture(
    on: Api, starter: FakeStarter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    path = f"/v1/studies/{sid}/property/captures"
    no_pin = await on.post("alice", path, {})
    assert no_pin.status_code == 422 and no_pin.json()["code"] == E.CAPTURE_NO_ADDRESS
    await put_pin(on, "alice", sid, {"address": "1 Main St"})
    queued = await on.post("alice", path, {})
    assert queued.status_code == 202, queued.text
    capture = queued.json()
    assert capture["status"] == "queued" and capture["message"] == "Property pictures are queued."
    assert starter.started == [capture["id"]]
    busy = await on.post("alice", path, {})
    assert busy.status_code == 409 and busy.json()["code"] == E.CAPTURE_IN_PROGRESS
    async with session_scope(sessionmaker) as session:
        row = await session.get(PropertyCapture, uuid.UUID(capture["id"]))
        assert row is not None
        row.status, row.finished_at = "succeeded", datetime.now(UTC)
        # As a real capture does: its address search places the pin's point, and the views
        # are taken there.
        pin = await session.get(PropertyPin, uuid.UUID(sid))
        assert pin is not None
        pin.lat, pin.lon, pin.source = 41.60, -93.60, "search"
        session.add(view_row(sid, capture["id"], lat=41.60, lon=-93.60))
    recent = await on.post("alice", path, {})
    assert recent.status_code == 200 and recent.json()["id"] == capture["id"]
    # Confirming the pin where it is does not spend a new capture either.
    tag = (await on.get("alice", f"/v1/studies/{sid}/property")).headers["ETag"]
    body = {"address": "1 Main St", "lat": 41.60, "lon": -93.60, "confirmed": True}
    assert (await put_pin(on, "alice", sid, body, **{"If-Match": tag})).status_code == 200
    again = await on.post("alice", path, {})
    assert again.status_code == 200 and again.json()["id"] == capture["id"]
    forced = await on.post("alice", path, {"force": True})
    assert forced.status_code == 202 and len(starter.started) == 2
    async with session_scope(sessionmaker) as session:
        kinds = (
            await session.scalars(
                select(StudyEvent.event_type).where(StudyEvent.study_id == uuid.UUID(sid))
            )
        ).all()
        assert kinds.count("capture.requested") == 2 and "property.pin_set" in kinds


@pytest.mark.parametrize("placed_by", ["search", "engineer"])
async def test_a_new_address_on_a_confirmed_house_starts_the_property_over(
    on: Api,
    starter: FakeStarter,
    sessionmaker: async_sessionmaker[AsyncSession],
    placed_by: str,
) -> None:
    """The Property page's "Change the address" on a confirmed house (EVAL_REPORT 205) sends
    the new address alone. The point, the search's label and check, and the confirmation go
    with the old address; the old pictures read as taken elsewhere; and the next capture is a
    new one, not the recent one handed back."""
    sid = (await on.create_study("alice"))["id"]
    path = f"/v1/studies/{sid}/property/captures"
    await put_pin(on, "alice", sid, {"address": "1 Main St"})
    capture = (await on.post("alice", path, {})).json()
    async with session_scope(sessionmaker) as session:
        row = await session.get(PropertyCapture, uuid.UUID(capture["id"]))
        pin = await session.get(PropertyPin, uuid.UUID(sid))
        assert row is not None and pin is not None
        row.status, row.finished_at = "succeeded", datetime.now(UTC)
        pin.lat, pin.lon, pin.source = 41.60, -93.60, placed_by
        if placed_by == "search":
            pin.place_label = "1 Main St, Anytown (match)"
            pin.placement_check = {
                "status": "refused",
                "by": None,
                "applied": False,
                "searched": [-93.60, 41.60],
                "point": None,
                "moved_m": None,
                "building": None,
                "address_point": None,
                "why": "the nearest building is 3 m from the point",
                "code": E.GEO_PIN_AMBIGUOUS,
                "disagreement": None,
            }
        session.add(view_row(sid, capture["id"], lat=41.60, lon=-93.60))
    tag = (await on.get("alice", f"/v1/studies/{sid}/property")).headers["ETag"]
    body = {"address": "1 Main St", "lat": 41.60, "lon": -93.60, "confirmed": True}
    confirmed = await put_pin(on, "alice", sid, body, **{"If-Match": tag})
    assert confirmed.status_code == 200 and confirmed.json()["confirmed"] is True
    before = (await on.get("alice", f"/v1/studies/{sid}/property")).json()
    assert [v["stale"] for v in before["capture"]["views"]] == [False]

    changed = await put_pin(
        on, "alice", sid, {"address": "9 Other Rd"}, **{"If-Match": confirmed.headers["ETag"]}
    )
    assert changed.status_code == 200, changed.text
    after = changed.json()
    assert (after["address"], after["lat"], after["lon"]) == ("9 Other Rd", None, None)
    assert (after["confirmed"], after["confirmed_at"], after["place_label"]) == (False, None, None)
    assert after["version"] == confirmed.json()["version"] + 1
    async with session_scope(sessionmaker) as session:
        pin = await session.get(PropertyPin, uuid.UUID(sid))
        assert pin is not None
        assert (pin.confirmed_by, pin.placement_check) == (None, None)
    shown = (await on.get("alice", f"/v1/studies/{sid}/property")).json()
    assert [v["stale"] for v in shown["capture"]["views"]] == [True]
    fresh = await on.post("alice", path, {})
    assert fresh.status_code == 202 and fresh.json()["id"] != capture["id"]
    assert len(starter.started) == 2
    # Nothing can be confirmed until the new address has a point.
    early = await put_pin(on, "alice", sid, {"address": "9 Other Rd", "confirmed": True})
    assert early.status_code == 422


async def test_a_start_that_fails_leaves_the_capture_failed(
    on: Api, starter: FakeStarter, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = (await on.create_study("alice"))["id"]
    await put_pin(on, "alice", sid, {"address": "1 Main St"})
    starter.fail = True
    refused = await on.post("alice", f"/v1/studies/{sid}/property/captures", {})
    assert refused.status_code == 503 and refused.json()["code"] == E.CAPTURE_UNAVAILABLE
    async with session_scope(sessionmaker) as session:
        (row,) = (await session.scalars(select(PropertyCapture))).all()
        assert (row.status, row.code) == ("failed", E.CAPTURE_UNAVAILABLE)
    starter.fail = False
    assert (await on.post("alice", f"/v1/studies/{sid}/property/captures", {})).status_code == 202


async def test_captures_are_refused_while_off(api: Api, off_api: Api, seed: Seed) -> None:
    sid = (await off_api.create_study("alice"))["id"]
    off = await off_api.post("alice", f"/v1/studies/{sid}/property/captures", {})
    assert off.status_code == 409 and off.json()["code"] == E.CAPTURE_OFF
    assert (await off_api.get("alice", "/v1/capabilities")).json()["property_capture"] is False
    # On as shipped (EVAL_REPORT 194).
    assert (await api.get("alice", "/v1/capabilities")).json()["property_capture"] is True


async def test_a_views_image_and_staleness(
    on: Api,
    storage: LocalStorage,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    sid = (await on.create_study("alice"))["id"]
    await put_pin(on, "alice", sid, {"address": "1 Main St", "lat": 41.60, "lon": -93.60})
    capture_id = (await on.post("alice", f"/v1/studies/{sid}/property/captures", {})).json()["id"]
    uri = f"gs://test-bucket/studies/{sid}/captures/{capture_id}/aerial-close.png"
    await storage.put(uri, PNG, "image/png")
    async with session_scope(sessionmaker) as session:
        view = CaptureView(
            study_id=uuid.UUID(sid),
            capture_id=uuid.UUID(capture_id),
            pin_version=1,
            kind="aerial",
            label="aerial-close",
            lat=41.60,
            lon=-93.60,
            ground_alt_m=250,
            range_m=120,
            fov_deg=35,
            heading_deg=0,
            tilt_deg=0,
            pixel_size_m=0.084,
            imagery_date="8/4/2026",
            width=1440,
            height=900,
            uri=uri,
            sha256="a" * 64,
            bytes=len(PNG),
            source="Aerial imagery",
            captured_at=datetime.now(UTC),
        )
        session.add(view)
        await session.flush()
        view_id = view.id
    image = await on.get("alice", f"/v1/studies/{sid}/property/views/{view_id}/image")
    assert image.status_code == 200 and image.content == PNG
    assert image.headers["ETag"] == f'"{"a" * 64}"'
    cached = await on.client.get(
        f"/v1/studies/{sid}/property/views/{view_id}/image",
        headers={**bearer("alice"), "If-None-Match": image.headers["ETag"]},
    )
    assert cached.status_code == 304
    # Confirming the pin where it is (the version goes up, the point does not move) keeps the
    # views current: no new capture is called for.
    tag = (await on.get("alice", f"/v1/studies/{sid}/property")).headers["ETag"]
    confirm = await put_pin(
        on,
        "alice",
        sid,
        {"address": "1 Main St", "lat": 41.60, "lon": -93.60, "confirmed": True},
        **{"If-Match": tag},
    )
    assert confirm.status_code == 200, confirm.text
    views = (await on.get("alice", f"/v1/studies/{sid}/property")).json()["capture"]["views"]
    assert [v["stale"] for v in views] == [False]
    # Moving it about 1.1 km makes them stale.
    await put_pin(on, "alice", sid, {"address": "1 Main St", "lat": 41.61, "lon": -93.60})
    views = (await on.get("alice", f"/v1/studies/{sid}/property")).json()["capture"]["views"]
    assert [v["stale"] for v in views] == [True]
    assert (
        await on.get("bob", f"/v1/studies/{sid}/property/views/{view_id}/image")
    ).status_code == 404


async def test_operators_read_the_incidents_and_the_health_member(
    on: Api, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with session_scope(sessionmaker) as session:
        now = datetime.now(UTC)
        session.add(
            CaptureIncident(
                code=E.CAPTURE_RECAPTCHA,
                occurrences=3,
                first_seen_at=now,
                last_seen_at=now,
                last_url="https://earth.google.com/web/",
                last_http_status=200,
            )
        )
    assert (await on.get("alice", "/v1/ops/capture-incidents")).status_code == 403
    listed = (await on.get(OPERATOR, "/v1/ops/capture-incidents")).json()["items"]
    assert [(i["code"], i["occurrences"]) for i in listed] == [(E.CAPTURE_RECAPTCHA, 3)]
    assert "reCAPTCHA" in listed[0]["what"]
    health = (await on.get(OPERATOR, "/v1/ops/health")).json()["property_capture"]
    assert health["enabled"] is True and health["breaker"]["state"] == "closed"
    assert health["used"]["loads_hour_cap"] == 6


async def test_dates_leaf_notes_and_the_view_to_measure_on(
    on: Api,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    sid = (await on.create_study("alice"))["id"]
    await put_pin(on, "alice", sid, {"address": "1 Main St", "lat": 43.85, "lon": -103.20})
    capture_id = (await on.post("alice", f"/v1/studies/{sid}/property/captures", {})).json()["id"]
    common: dict[str, Any] = {
        "study_id": uuid.UUID(sid),
        "capture_id": uuid.UUID(capture_id),
        "pin_version": 1,
        "lat": 43.85,
        "lon": -103.20,
        "ground_alt_m": 250,
        "range_m": 165.33,
        "fov_deg": 35,
        "heading_deg": 0,
        "tilt_deg": 0,
        "pixel_size_m": 0.0841,
        "width": 1440,
        "height": 900,
        "sha256": "a" * 64,
        "bytes": 10,
        "source": "Aerial imagery",
        "captured_at": datetime.now(UTC),
    }
    rows = [
        ("aerial", "aerial-close", "8/4/2026", date(2026, 8, 4), "leaf-on", 0.78, {}),
        ("history", "history-2021-03-12", "3/12/2021", date(2021, 3, 12), "leaf-off", 0.17, {}),
        ("history", "history-2017-04-22", "4/22/2017", date(2017, 4, 22), "leaf-off", 0.49, {}),
        (
            "street",
            "street-front",
            None,
            None,
            "unknown",
            None,
            {"tilt_deg": 90, "pixel_size_m": None, "camera_lat": 43.8505, "camera_lon": -103.20},
        ),
    ]
    ids: dict[str, uuid.UUID] = {}
    async with session_scope(sessionmaker) as session:
        for kind, label, text, on_date, leaf, green, extra in rows:
            view = CaptureView(
                **{
                    **common,
                    "kind": kind,
                    "label": label,
                    "uri": f"gs://test-bucket/{label}.png",
                    "imagery_date": text,
                    "imagery_on": on_date,
                    "imagery_date_note": "status-bar" if text else "not read",
                    "leaf": leaf,
                    "green_share": green,
                    **extra,
                }
            )
            session.add(view)
            await session.flush()
            ids[label] = view.id
        capture = await session.get(PropertyCapture, uuid.UUID(capture_id))
        assert capture is not None
        capture.notes = [
            {
                "part": "street",
                "code": E.CAPTURE_STREET_REFUSED,
                "message": "Street-level pictures are not available yet.",
            }
        ]
    body = (await on.get("alice", f"/v1/studies/{sid}/property")).json()["capture"]
    assert body["measure_on"] == str(ids["history-2021-03-12"])
    assert body["notes"] == [
        {
            "part": "street",
            "code": E.CAPTURE_STREET_REFUSED,
            "message": "Street-level pictures are not available yet.",
        }
    ]
    views = {v["label"]: v for v in body["views"]}
    assert views["history-2021-03-12"]["imagery_on"] == "2021-03-12"
    assert views["history-2021-03-12"]["leaf"] == "leaf-off"
    assert views["history-2021-03-12"]["green_share"] == pytest.approx(0.17)
    assert views["street-front"]["camera_lat"] == 43.8505
    assert views["street-front"]["imagery_date"] is None
    assert views["street-front"]["imagery_date_note"] == "not read"
    assert "google" not in str(body).lower()


async def test_every_part_a_capture_can_note_is_returned(
    on: Api,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """A note of each part the runner writes (history, street, date, the terrain height of
    EVAL_REPORT 129.3 and the surface's heights of 176) comes back with the engineer's
    sentence: a part the response model did not know would make the whole property
    unreadable."""
    from basis.capture import messages

    sid = (await on.create_study("alice"))["id"]
    await put_pin(on, "alice", sid, {"address": "1 Main St", "lat": 43.85, "lon": -103.20})
    capture_id = (await on.post("alice", f"/v1/studies/{sid}/property/captures", {})).json()["id"]
    notes = [
        {"part": part, "code": code, "message": messages.part(code)}
        for part, code in (
            ("history", E.CAPTURE_HISTORY_UNAVAILABLE),
            ("street", E.CAPTURE_STREET_REFUSED),
            ("date", E.CAPTURE_DATE_UNREAD),
            ("terrain", E.CAPTURE_TERRAIN_UNREAD),
            ("surface", E.AERIAL_SURFACE_UNREAD),  # EVAL_REPORT 176
        )
    ]
    assert {n["code"] for n in notes} >= set(messages.PART) - {E.CAPTURE_STREET_NO_COVERAGE}
    async with session_scope(sessionmaker) as session:
        capture = await session.get(PropertyCapture, uuid.UUID(capture_id))
        assert capture is not None
        capture.notes = notes
    response = await on.get("alice", f"/v1/studies/{sid}/property")
    assert response.status_code == 200
    body = response.json()["capture"]
    assert body["notes"] == notes
    assert "google" not in str(body).lower()
