"""Step pictures written to PostgreSQL and read back by the trace (EVAL_REPORT 170).

* A whole gather with lidar (a scripted house) through the Postgres store and the Postgres
  picture index: one ``step_pictures`` row a step and one for the points, each naming a file
  in storage whose bytes hash to its sha256; the trace (files opened) lists exactly those
  rows, each ``ok``, and its picture totals add up; the gather's current view, read back from
  the database, is the aerial a retried attempt draws on.
* A file deleted after it was written is a ``file_missing`` gap on its entry; a file that
  is in storage with no row is never listed (no false positive).
* A row the database refuses (its own write fails) never fails the step: it is logged and
  nothing is listed.
* ``python -m basis.audit.study_trace --save-pictures`` copies each picture whose bytes match.
"""

from __future__ import annotations

import io
import logging
import uuid
from pathlib import Path
from typing import Any

import pytest
from dbtest_support import Factory
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_geo_store import LAT, LON, SOURCES, servers

from basis.audit import trace_console
from basis.audit.trace_files import read_files, referenced_files
from basis.db.models import PropertyPin, StepPicture
from basis.db.repositories.public_geo import PublicGeoRepository
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.geo import gather as g
from basis.geo import lidar, shell, step_pictures
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.pg_store import PgGeoStore
from basis.pictures import Drawn, Pictures, Where
from basis.pictures.pg_store import pg_picture_sink, study_pictures
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]
CONFIG = GatherConfig(extent_m=60, max_px=128, history=False, lidar=True, shell=True)


def house(lon: float, lat: float) -> shell.ShellPoints:
    from tests.unit.geo.test_gather import shell_points  # the unit tests' scripted house

    return shell_points(lon, lat)


@pytest.fixture
def lidar_here(monkeypatch: pytest.MonkeyPatch) -> None:
    async def found(*_a: Any, **_k: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead | None:
        return shell.PointsRead(house(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)


async def seeded(sm: Sessions) -> tuple[uuid.UUID, uuid.UUID]:
    async with session_scope(sm) as session:
        study = await Factory(session).study()
        pin = PropertyPin(study_id=study.id, lat=LAT, lon=LON, source="engineer", version=1)
        session.add(pin)
        await session.flush()
        row = await PublicGeoRepository(session).create_gather(study.id, user_id=None, pin=pin)
        return study.id, row.id


async def gathered(sm: Sessions, tmp_path: Path) -> tuple[uuid.UUID, uuid.UUID, LocalStorage]:
    sid, gid = await seeded(sm)
    storage = LocalStorage(tmp_path)
    gatherer = Gatherer(
        PgGeoStore(sm),
        storage,
        "test-bucket",
        servers().client(retries=0),
        config=CONFIG,
        sources=SOURCES,
        pictures=Pictures(storage, pg_picture_sink(sm)),
    )
    assert await gatherer.run(gid) == "succeeded"
    return sid, gid, storage


async def trace(sm: Sessions, sid: uuid.UUID, storage: LocalStorage | None) -> dict[str, Any]:
    rows = await trace_console.load(sm, sid)
    assert rows is not None
    return await trace_console.document_for(
        rows, storage, verify=storage is not None, payloads=False
    )


async def test_a_gather_writes_one_row_a_step_and_the_trace_checks_each_file(
    committed: Sessions, tmp_path: Path, lidar_here: None
) -> None:
    sid, gid, storage = await gathered(committed, tmp_path)
    async with session_scope(committed) as session:
        rows = await study_pictures(session, sid)
    slugs = [slug for _, _, slug in step_pictures.STEPS]
    assert [r.label for r in rows] == ["points", *slugs]
    assert all(r.status == "saved" and r.work_id == gid and r.source == "lidar" for r in rows)
    document = await trace(committed, sid, storage)
    listed = [e for e in document["entries"] if e["kind"] == "picture"]
    assert [e["ids"]["id"] for e in listed] == [str(r.id) for r in rows]
    assert all(e["detail"]["files"][0]["check"] == "ok" for e in listed)
    assert document["pictures"]["saved"] == len(rows)
    assert document["pictures"]["bytes"] == sum(r.bytes or 0 for r in rows)
    assert "picture_not_saved" not in {gap["code"] for gap in document["gaps"]}
    # The current view the gather stored is what a retried attempt draws on.
    aerial = await g.Gatherer(
        PgGeoStore(committed),
        storage,
        "test-bucket",
        servers().client(retries=0),
        config=CONFIG,
    )._stored_aerial(await PgGeoStore(committed).gather(gid))  # type: ignore[arg-type]
    assert aerial is not None and aerial.label == "current-good-2020"


async def test_a_deleted_file_is_a_gap_and_a_stray_file_is_never_listed(
    committed: Sessions, tmp_path: Path, lidar_here: None
) -> None:
    sid, _gid, storage = await gathered(committed, tmp_path)
    async with session_scope(committed) as session:
        rows = await study_pictures(session, sid)
    gone = rows[3].uri
    assert gone is not None
    storage.path_for(gone).unlink()
    stray = gone.replace(rows[3].label, "99-stray")
    await storage.put(stray, b"a file nobody recorded", "image/jpeg")
    document = await trace(committed, sid, storage)
    [gap] = [g for g in document["gaps"] if g["code"] == "file_missing"]
    assert gone in gap["items"][0]["reason"]
    loaded = await trace_console.load(committed, sid)
    assert loaded is not None
    assert stray not in {ref.uri for ref in referenced_files(loaded)}
    found = await read_files(storage, referenced_files(loaded))
    assert found[gone].present is False


async def test_a_refused_row_never_fails_the_step(
    committed: Sessions, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sid, _gid = await seeded(committed)
    storage = LocalStorage(tmp_path)
    pictures = Pictures(storage, pg_picture_sink(committed))
    where = Where(sid, "lidar", None, "x" * 101, "too-long-a-step")  # the step check refuses
    with caplog.at_level(logging.WARNING):
        got = await pictures.keep(
            where, f"gs://test-bucket/studies/{sid}/pictures/x.jpg", Drawn(b"jpeg", "image/jpeg")
        )
    assert got is None
    assert any(getattr(r, "error_code", None) == E.PICTURE_NOT_RECORDED for r in caplog.records)
    async with session_scope(committed) as session:
        assert (
            await session.scalars(select(StepPicture).where(StepPicture.study_id == sid))
        ).all() == []


async def test_save_pictures_copies_each_matching_picture(
    committed: Sessions, tmp_path: Path, lidar_here: None
) -> None:
    sid, _gid, storage = await gathered(committed, tmp_path / "store")
    async with session_scope(committed) as session:
        rows = await study_pictures(session, sid)
    changed = rows[2].uri
    assert changed is not None
    storage.path_for(changed).write_bytes(b"changed after it was written")
    document = await trace(committed, sid, storage)
    out = tmp_path / "out"
    lines = await trace_console.save_pictures(storage, document, out)
    written = sorted(p.name for p in out.iterdir())
    assert len(written) == len(rows) - 1 and lines[0].startswith(f"saved {len(rows) - 1} ")
    assert any(changed in line and "no longer match" in line for line in lines)
    jpeg = next(p for p in out.iterdir() if p.name.endswith("07-on-the-photo.jpg"))
    from PIL import Image

    with Image.open(io.BytesIO(jpeg.read_bytes())) as image:
        assert image.format == "JPEG"
