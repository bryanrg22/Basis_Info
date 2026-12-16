"""The lidar outcome on the ``geo.completed`` timeline event (EVAL_REPORT 161), on Postgres
(``basis.geo.pg_store.PgGeoStore.finish``; docs/api/TIMELINE_AND_AUDIT.md).

Before section 161 the event's detail was ``gather_id``, ``views`` and ``failed``: a reader of
the timeline could not tell a gather that used the lidar from one that found none. Now it has
a ``lidar`` member beside them (the three keep their names and values): the outcome, the
source, the project and year, the shell's first refusal, the footprint on record; and, where no
lidar record was stored to carry them, the settings in force. The event the timeline route
serves is the row checked here."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_geo_store import SOURCES, seeded, servers

from basis.db.models import GeoGather, StudyEvent
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.geo import noaa, trace
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.pg_store import PgGeoStore
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
SETTINGS = GatherConfig().lidar_settings()
KEYS = {
    "outcome",
    "source",
    "project",
    "year",
    "code",
    "shell",
    "shell_code",
    "footprint_on_record",
}


async def completed(
    sm: async_sessionmaker[AsyncSession], study_id: uuid.UUID
) -> tuple[StudyEvent, GeoGather]:
    async with session_scope(sm) as session:
        (event,) = (
            await session.scalars(
                select(StudyEvent).where(
                    StudyEvent.study_id == study_id, StudyEvent.event_type == "geo.completed"
                )
            )
        ).all()
        gather = await session.get(GeoGather, event.entity_id)
        assert gather is not None
        return event, gather


async def finished(
    sm: async_sessionmaker[AsyncSession],
    sources: list[dict[str, Any]],
    lidar: dict[str, Any] | None,
    settings: dict[str, Any] | None = SETTINGS,
) -> tuple[StudyEvent, GeoGather]:
    study_id, gather_id = await seeded(sm)
    store = PgGeoStore(sm)
    assert await store.start(gather_id, now=NOW) is not None
    await store.finish(
        gather_id,
        sources=sources,
        lidar=lidar,
        code=E.GEO_COMPLETED,
        now=NOW,
        settings=settings,
    )
    return await completed(sm, study_id)


def outcome(status: str, code: str | None = None, source: str = trace.FEDERAL_LIDAR_SOURCE) -> Any:
    return {"source": source, "kind": "lidar", "status": status, "code": code, "seconds": 0.2}


async def test_a_gather_that_used_the_lidar_says_which_and_what_the_shell_did(
    committed: async_sessionmaker[AsyncSession],
) -> None:
    lidar = {
        "project": "IA_Test_2020",
        "year": 2020,
        "shell": {
            "method": "basis.geo.shell",
            "code": E.GEO_LIDAR_FOOTPRINT_UNCERTAIN,
            "refusals": [{"what": "walls", "code": E.GEO_LIDAR_FOOTPRINT_UNCERTAIN}],
        },
        "structure": {"source": "us-usa-structures", "outline": [[0, 0], [1, 0], [1, 1]]},
        trace.SETTINGS: SETTINGS,
    }
    failed_view = {"source": "state", "kind": "current", "status": "failed", "code": "x"}
    event, gather = await finished(committed, [failed_view, outcome("ok")], lidar)
    detail = event.detail
    # what the event held before, by the same names
    assert (detail["gather_id"], detail["views"], detail["failed"]) == (str(gather.id), 0, 1)
    assert set(detail) == {"gather_id", "views", "failed", "lidar"}
    assert detail["lidar"] == {
        "outcome": "used",
        "source": trace.FEDERAL_LIDAR_SOURCE,
        "project": "IA_Test_2020",
        "year": 2020,
        "code": None,
        "shell": "refused",
        "shell_code": E.GEO_LIDAR_FOOTPRINT_UNCERTAIN,
        "footprint_on_record": True,
    }
    # the settings are on the record the gather stored, not twice on the timeline
    assert gather.lidar is not None and gather.lidar[trace.SETTINGS] == SETTINGS
    assert (event.code, event.actor_type, event.entity_type) == (
        E.GEO_COMPLETED,
        "system",
        "geo_gather",
    )


async def test_the_second_source_is_named_when_the_federal_index_had_none(
    committed: async_sessionmaker[AsyncSession],
) -> None:
    lidar = {"source": noaa.SOURCE, "project": "noaa-1234", "year": 2019, "shell": {"method": "m"}}
    event, _ = await finished(
        committed, [outcome("none", E.GEO_NO_LIDAR), outcome("ok", source=noaa.SOURCE)], lidar
    )
    got = event.detail["lidar"]
    assert (got["outcome"], got["source"], got["project"], got["year"]) == (
        "used",
        noaa.SOURCE,
        "noaa-1234",
        2019,
    )
    assert (got["shell"], got["shell_code"], got["footprint_on_record"]) == ("drafted", None, None)


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        ([outcome("none", E.GEO_NO_LIDAR)], ("none", E.GEO_NO_LIDAR)),
        ([outcome("failed", E.GEO_SOURCE_TIMEOUT)], ("failed", E.GEO_SOURCE_TIMEOUT)),
        ([{"source": "state", "kind": "current", "status": "ok"}], ("off", None)),
        ([], ("off", None)),
    ],
)
async def test_a_gather_with_no_lidar_record_says_why_and_under_which_settings(
    committed: async_sessionmaker[AsyncSession],
    sources: list[dict[str, Any]],
    expected: tuple[str, str | None],
) -> None:
    event, gather = await finished(committed, sources, None)
    got = event.detail["lidar"]
    assert (got["outcome"], got["code"]) == expected
    assert got["source"] == (None if expected[0] == "off" else trace.FEDERAL_LIDAR_SOURCE)
    assert (got["project"], got["year"], got["shell"], got["shell_code"]) == (None,) * 4
    assert got[trace.SETTINGS] == SETTINGS and set(got) == KEYS | {trace.SETTINGS}
    assert gather.lidar is None  # nothing stored where nothing was read


async def test_a_store_called_without_settings_writes_the_outcome_alone(
    committed: async_sessionmaker[AsyncSession],
) -> None:
    """``settings`` is optional on the store (a caller from before section 161)."""
    event, _ = await finished(committed, [outcome("none", E.GEO_NO_LIDAR)], None, settings=None)
    assert set(event.detail["lidar"]) == KEYS


async def test_a_whole_gather_with_the_lidar_off_records_that_it_did_not_ask(
    committed: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """The gatherer itself, on the path ``test_geo_store`` runs: the event it writes."""
    study_id, gather_id = await seeded(committed)
    config = GatherConfig(extent_m=9.6, max_px=64, lidar=False)
    gatherer = Gatherer(
        PgGeoStore(committed),
        LocalStorage(tmp_path),
        "test-bucket",
        servers().client(retries=0),
        config=config,
        sources=SOURCES,
    )
    assert await gatherer.run(gather_id) == "succeeded"
    event, gather = await completed(committed, study_id)
    assert (event.detail["views"], event.detail["failed"]) == (1, 1)
    got = event.detail["lidar"]
    assert got["outcome"] == "off" and got[trace.SETTINGS] == config.lidar_settings()
    assert got[trace.SETTINGS]["GEO_LIDAR"] is False
    assert gather.lidar is None


async def test_a_gather_already_ended_writes_no_second_event(
    committed: async_sessionmaker[AsyncSession],
) -> None:
    study_id, gather_id = await seeded(committed)
    store = PgGeoStore(committed)
    await store.start(gather_id, now=NOW)
    for _ in range(2):
        await store.finish(
            gather_id, sources=[], lidar=None, code=E.GEO_COMPLETED, now=NOW, settings=SETTINGS
        )
    await completed(committed, study_id)  # exactly one
