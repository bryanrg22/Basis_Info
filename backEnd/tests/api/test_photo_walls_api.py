"""``GEO_PHOTO_WALLS`` over HTTP (EVAL_REPORT 180), on the real app and database:
``GET .../property/public`` serves the side facing the street from the newest succeeded
capture's street picture (its camera and date), each side's view and the outside photo groups
of the study's current revision tied to it, and the untied groups with their reasons. With the
setting off the response is what it was; with no street picture only compass names tie; a
street view with no camera position, an older capture's street picture, another revision's
groups and indoor rooms are not used."""

from __future__ import annotations

import math
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
from apitest_support import BASE_URL, Api, FakeVerifier, Seed
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_public_geo import (
    LAT,
    LON,
    FakeStarter,
    app_with,
    finish_with_records,
    put_pin,
)

from basis.db.models import CaptureView, GeoGather, PropertyCapture, Room, Study
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.geo.geometry import from_mercator, to_mercator

pytestmark = pytest.mark.integration


async def client(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Any,
    verifier: FakeVerifier,
    walls: bool,
) -> AsyncIterator[Api]:
    app: FastAPI = app_with(
        database_url,
        sessionmaker,
        storage,
        verifier,
        FakeStarter("public-geo-"),
        FakeStarter("property-capture-"),
        public_geo=True,
        property_capture=True,
        geo_photo_walls=walls,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as c:
        yield Api(c)


@pytest.fixture
async def walls_on(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Any,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    async for api in client(database_url, sessionmaker, storage, verifier, True):
        yield api


@pytest.fixture
async def walls_off(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: Any,
    verifier: FakeVerifier,
) -> AsyncIterator[Api]:
    async for api in client(database_url, sessionmaker, storage, verifier, False):
        yield api


def lonlat(east_m: float, north_m: float) -> tuple[float, float]:
    """A point this far east and north of the pin (the shell's own Mercator frame)."""
    k = math.cos(math.radians(LAT))
    cx, cy = to_mercator(LON, LAT)
    return from_mercator(cx + east_m / k, cy + north_m / k)


RING = [list(lonlat(e, n)) for e, n in ((-10, -5), (10, -5), (10, 5), (-10, 5))]


async def gathered(api: Api, sessionmaker: async_sessionmaker[AsyncSession], storage: Any) -> str:
    sid = (await api.create_study("alice"))["id"]
    await put_pin(api, "alice", sid, {"lat": LAT, "lon": LON})
    gid = (await api.post("alice", f"/v1/studies/{sid}/property/public", {})).json()["id"]
    await finish_with_records(sessionmaker, storage, sid, gid)
    async with session_scope(sessionmaker) as session:
        row = await session.get(GeoGather, uuid.UUID(gid))
        assert row is not None
        row.lidar = {
            **row.lidar,
            "shell": {"code": None, "wall_outline": RING, "eave_main_m": 3.0},
        }
    return sid


async def add_rooms(
    sessionmaker: async_sessionmaker[AsyncSession], sid: str
) -> dict[str, uuid.UUID]:
    """Outside groups at the study's revision, one indoor room, one older revision's group."""
    ids: dict[str, uuid.UUID] = {}
    async with session_scope(sessionmaker) as session:
        study = await session.get(Study, uuid.UUID(sid))
        assert study is not None
        study.revision += 1  # a second revision, so the first one's groups are left out
        rev = study.revision
        rows = [
            Room(study_id=study.id, revision=rev, name=n, room_type="exterior", source="model")
            for n in ("Property Front", "Property Left Side", "North Elevation", "Gas Meter")
        ]
        rows.append(
            Room(
                study_id=study.id, revision=rev, name="Front Hall", room_type="hallway", source="m"
            )
        )
        if rev > 1:
            rows.append(
                Room(
                    study_id=study.id,
                    revision=rev - 1,
                    name="Rear",
                    room_type="exterior",
                    source="m",
                )
            )
        session.add_all(rows)
        await session.flush()
        ids = {r.name: r.id for r in rows}
    return ids


async def add_capture(
    sessionmaker: async_sessionmaker[AsyncSession],
    seed: Seed,
    sid: str,
    camera: tuple[float, float] | None,
    on_day: date | None,
    *,
    status: str = "succeeded",
    month: str | None = None,
    note: str | None = None,
) -> None:
    user = await seed.user("alice")
    async with session_scope(sessionmaker) as session:
        capture = PropertyCapture(
            study_id=uuid.UUID(sid), requested_by=user.id, status=status, pin_version=1
        )
        session.add(capture)
        await session.flush()
        session.add(
            CaptureView(
                study_id=uuid.UUID(sid),
                capture_id=capture.id,
                pin_version=1,
                kind="street",
                label="street-front",
                lat=LAT,
                lon=LON,
                ground_alt_m=100,
                range_m=20,
                fov_deg=60,
                heading_deg=0,
                tilt_deg=90,
                pixel_size_m=None,
                width=10,
                height=10,
                uri=f"gs://test-bucket/studies/{sid}/captures/{capture.id}/street-front.png",
                sha256="d" * 64,
                bytes=1,
                source="Street View",
                captured_at=datetime.now(UTC),
                imagery_on=on_day,
                imagery_date=month,
                imagery_date_note=note or (None if on_day else "the viewer showed no date"),
                camera_lon=None if camera is None else camera[0],
                camera_lat=None if camera is None else camera[1],
                pano_id=None if camera is None else "p" * 22,
            )
        )


async def shell_of(api: Api, sid: str) -> dict[str, Any]:
    got = await api.get("alice", f"/v1/studies/{sid}/property/public")
    assert got.status_code == 200, got.text
    return dict(got.json()["lidar"]["shell"])


async def test_the_street_side_and_the_photo_groups_are_served(
    walls_on: Api, seed: Seed, storage: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await gathered(walls_on, sessionmaker, storage)
    rooms = await add_rooms(sessionmaker, sid)
    await add_capture(sessionmaker, seed, sid, lonlat(0.0, -25.0), date(2023, 5, 2))
    shell = await shell_of(walls_on, sid)
    street = shell["street"]
    assert street["side"] == "south" and street["code"] is None
    assert street["off_deg"] == pytest.approx(0.0, abs=0.5)
    assert street["distance_m"] == pytest.approx(25.0, abs=0.5)
    assert (street["taken"]["start"], street["taken"]["what"]) == (
        "2023-05-02",
        "Street View panorama",
    )
    sides = {s["side"]: s for s in shell["sides"]}
    assert {k: v["view"] for k, v in sides.items()} == {
        "south": "front",
        "west": "left",
        "east": "right",
        "north": "rear",
    }
    assert sides["south"]["faces_street"] is True and sides["north"]["faces_street"] is False
    assert [g["room_id"] for g in sides["south"]["photo_groups"]] == [str(rooms["Property Front"])]
    assert [g["name"] for g in sides["west"]["photo_groups"]] == ["Property Left Side"]
    assert [(g["name"], g["tied_by"]) for g in sides["north"]["photo_groups"]] == [
        ("North Elevation", "compass word")
    ]
    assert sides["east"]["photo_groups"] == []
    assert [g["name"] for g in shell["photo_groups_untied"]] == ["Gas Meter"]  # no hall, no Rear


async def test_no_street_picture_with_a_camera_ties_only_compass_names(
    walls_on: Api, seed: Seed, storage: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await gathered(walls_on, sessionmaker, storage)
    await add_rooms(sessionmaker, sid)
    shell = await shell_of(walls_on, sid)
    assert shell["street"]["code"] == E.GEO_PHOTO_NO_STREET and shell["street"]["taken"] is None
    # A street view kept without its camera position (CAPTURE_STREET_LOOKUP off) is not used,
    # nor is a newer capture that did not succeed.
    await add_capture(sessionmaker, seed, sid, None, None)
    await add_capture(sessionmaker, seed, sid, lonlat(0.0, -25.0), None, status="failed")
    shell = await shell_of(walls_on, sid)
    assert shell["street"]["code"] == E.GEO_PHOTO_NO_STREET
    sides = {s["side"]: s for s in shell["sides"]}
    assert all(s["view"] is None and s["faces_street"] is None for s in sides.values())
    assert [g["name"] for g in sides["north"]["photo_groups"]] == ["North Elevation"]
    untied = {g["name"]: g["why"] for g in shell["photo_groups_untied"]}
    assert set(untied) == {"Property Front", "Property Left Side", "Gas Meter"}
    assert "not known" in untied["Property Front"]


async def test_a_corner_camera_is_refused_and_its_date_still_shown(
    walls_on: Api, seed: Seed, storage: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await gathered(walls_on, sessionmaker, storage)
    await add_capture(sessionmaker, seed, sid, lonlat(25.0, -25.0), None)
    street = (await shell_of(walls_on, sid))["street"]
    assert street["side"] is None and street["code"] == E.GEO_PHOTO_CORNER
    assert street["taken"]["precision"] == "unknown"
    assert street["taken"]["note"] == "the viewer showed no date"


async def test_off_serves_the_shell_as_before(
    walls_off: Api, seed: Seed, storage: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    sid = await gathered(walls_off, sessionmaker, storage)
    await add_rooms(sessionmaker, sid)
    await add_capture(sessionmaker, seed, sid, lonlat(0.0, -25.0), date(2023, 5, 2))
    shell = await shell_of(walls_off, sid)
    assert shell["street"] is None and shell["photo_groups_untied"] == []
    for side in shell["sides"]:
        assert side["view"] is None and side["faces_street"] is None
        assert side["photo_groups"] == []


async def test_the_panoramas_month_from_its_own_record_dates_the_street_side(
    walls_on: Api, seed: Seed, storage: Any, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """EVAL_REPORT 183: a street view the capture kept with the lookup's month
    (``CAPTURE_STREET_LOOKUP``) is dated to that month, as the service gives no day."""
    sid = await gathered(walls_on, sessionmaker, storage)
    await add_rooms(sessionmaker, sid)
    await add_capture(
        sessionmaker, seed, sid, lonlat(0.0, -25.0), None, month="2024-02", note="its own record"
    )
    street = (await shell_of(walls_on, sid))["street"]
    assert street["side"] == "south"
    assert street["taken"] == {
        "source": "Street View",
        "what": "Street View panorama",
        "start": "2024-02-01",
        "end": "2024-02-29",
        "precision": "range",
        "how": "published",
        "note": "its own record",
    }
    # Any other text in the date slot is not read as a month: the date stays unknown.
    await add_capture(sessionmaker, seed, sid, lonlat(0.0, -25.0), None, month="2/2024")
    assert (await shell_of(walls_on, sid))["street"]["taken"]["precision"] == "unknown"
