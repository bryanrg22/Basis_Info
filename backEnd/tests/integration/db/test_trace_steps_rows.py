"""Step starts and gather / capture steps, written to PostgreSQL and read back by the trace
(EVAL_REPORT 167).

* The study worker's interceptor writes an ``activity.started`` row before each attempt runs:
  attempt 1 fails (start and end rows), attempt 2 is held mid-way (what a killed worker leaves);
  read at that moment, the trace from the database says attempt 2 started and has no end.
* A whole gather through the geo worker's interceptor (:class:`WorkStepInterceptor` with
  :func:`pg_resolver`) and the Postgres store, one source answering 503: every step row carries
  the study, the firm (``org_id``, set by the database), the gather, the attempt's Temporal ids
  and the request id of the API request that asked for the gather; the failed source is a
  ``failed`` step with the incident's code; the trace reads the steps, reports the source's
  failure and no ``worker_steps_not_recorded``; an older gather with no step rows still does.
* A capture step through the Postgres capture store, read back by the trace.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from pathlib import Path
from typing import Any

import pytest
from dbtest_support import Factory
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio.testing import ActivityEnvironment
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput
from test_geo_store import LAT, LON, SOURCES, servers  # the gather's mocked servers

from basis.audit import trace_console
from basis.capture.pg_store import PgCaptureStore
from basis.db.models import GeoGather, GeoIncident, PropertyCapture, PropertyPin, StudyEvent
from basis.db.repositories.public_geo import PublicGeoRepository
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.geo.activities import GeoActivities
from basis.geo.contracts import GatherInput
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.pg_store import PgGeoStore
from basis.obs.logging import bound
from basis.storage import LocalStorage
from basis.worker.interceptors import LoggingInterceptor
from basis.worker.work_steps import (
    StepRecorder,
    WorkContext,
    WorkRef,
    WorkStepInterceptor,
    pg_resolver,
)

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


async def events(sm: Sessions, study_id: uuid.UUID) -> list[StudyEvent]:
    async with session_scope(sm) as session:
        stmt = select(StudyEvent).where(StudyEvent.study_id == study_id).order_by(StudyEvent.seq)
        return list((await session.scalars(stmt)).all())


async def trace(sm: Sessions, study_id: uuid.UUID) -> dict[str, Any]:
    rows = await trace_console.load(sm, study_id)
    assert rows is not None
    return await trace_console.document_for(rows, None, verify=False, payloads=False)


def codes(document: dict[str, Any], group: str) -> list[str]:
    return [f["code"] for f in document[group]]


class Next(ActivityInboundInterceptor):
    def __init__(self, body: Any) -> None:
        self.body = body

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        return await self.body()


def environment(attempt: int, activity_type: str, activity_id: str = "1") -> ActivityEnvironment:
    env = ActivityEnvironment()
    env.info = dataclasses.replace(
        env.info,
        attempt=attempt,
        activity_type=activity_type,
        activity_id=activity_id,
        workflow_id="study-wf",
        workflow_run_id="run-1",
    )
    return env


# ------------------------------------------------------------------ attempt starts


async def test_a_held_second_attempt_is_on_the_record_as_started_and_open(
    committed: Sessions,
) -> None:
    async with session_scope(committed) as session:
        study = await Factory(session).study()
    sid = study.id

    @dataclasses.dataclass
    class StudyArg:
        study_id: str

    arg = ExecuteActivityInput(
        fn=lambda: None, args=[StudyArg(str(sid))], executor=None, headers={}
    )

    async def fails() -> None:
        raise RuntimeError("provider said no [BASIS-PROVIDER-001]")

    interceptor = LoggingInterceptor(committed)
    first = interceptor.intercept_activity(Next(fails))
    with pytest.raises(RuntimeError):
        await environment(1, "measure_rooms", "measure_rooms:r1").run(first.execute_activity, arg)

    entered, release = asyncio.Event(), asyncio.Event()

    async def held() -> str:
        entered.set()
        await release.wait()
        return "done"

    second = interceptor.intercept_activity(Next(held))
    task = asyncio.ensure_future(
        environment(2, "measure_rooms", "measure_rooms:r1").run(second.execute_activity, arg)
    )
    try:
        await entered.wait()
        # What the database holds at this moment is what a worker killed now would leave.
        rows = [(e.event_type, e.attempt) for e in await events(committed, sid)]
        assert rows == [
            ("activity.started", 1),
            ("activity.failed", 1),
            ("activity.started", 2),
        ]
        document = await trace(committed, sid)
        gap = next(g for g in document["gaps"] if g["code"] == "step_open")
        assert gap["count"] == 1
        assert "measure_rooms:r1 attempt 2 was started at" in gap["items"][0]["reason"]
        failed = next(p for p in document["problems"] if p["code"] == "step_failed")
        assert failed["open"] == 1
    finally:
        release.set()
        assert await task == "done"
    rows = [(e.event_type, e.attempt) for e in await events(committed, sid)]
    assert rows[-1] == ("activity.completed", 2)
    document = await trace(committed, sid)
    assert "step_open" not in codes(document, "gaps")
    assert next(p for p in document["problems"] if p["code"] == "step_failed")["open"] == 0
    started = [e for e in await events(committed, sid) if e.event_type == "activity.started"]
    assert all(e.started_at is not None and e.duration_ms is None for e in started)


# ------------------------------------------------------------------ a gather


async def requested_gather(sm: Sessions) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A gather asked for in an API request (``req-geo-1``), as ``POST .../geo`` does."""
    async with session_scope(sm) as session:
        study = await Factory(session).study()
        pin = PropertyPin(study_id=study.id, lat=LAT, lon=LON, source="engineer", version=1)
        session.add(pin)
        await session.flush()
        with bound(request_id="req-geo-1"):
            row = await PublicGeoRepository(session).create_gather(
                study.id, user_id=study.created_by, pin=pin
            )
        return study.id, study.org_id, row.id


async def test_a_gather_writes_its_steps_with_every_id_and_the_trace_reads_them(
    committed: Sessions, tmp_path: Path
) -> None:
    sid, org_id, gid = await requested_gather(committed)
    store = PgGeoStore(committed)
    # What the interceptor binds: the gather's study, the study's firm, the request on the
    # gather's geo.requested row, and the user who asked.
    async with session_scope(committed) as session:
        requested_by = (await session.get(GeoGather, gid)).requested_by  # type: ignore[union-attr]
    assert requested_by is not None
    assert await pg_resolver(committed)("geo", gid) == WorkContext(
        study_id=sid, org_id=org_id, request_id="req-geo-1", user_id=requested_by
    )
    assert await pg_resolver(committed)("geo", uuid.uuid4()) is None

    def gatherer(_heartbeat: Any) -> Gatherer:
        return Gatherer(
            store,
            LocalStorage(tmp_path),
            "test-bucket",
            servers().client(retries=0),
            config=GatherConfig(extent_m=9.6, max_px=64, lidar=False),
            sources=SOURCES,
        )

    activities = GeoActivities(gatherer, store)
    interceptor = WorkStepInterceptor(pg_resolver(committed), store.record_step)

    async def body() -> Any:
        return await activities.gather_public_geo(GatherInput(gather_id=str(gid)))

    run = interceptor.intercept_activity(Next(body))
    arg = ExecuteActivityInput(
        fn=lambda: None, args=[GatherInput(gather_id=str(gid))], executor=None, headers={}
    )
    env = environment(1, "gather_public_geo")
    env.info = dataclasses.replace(env.info, workflow_id=f"public-geo-{gid}", workflow_run_id="g1")
    result = await env.run(run.execute_activity, arg)
    assert result.status == "succeeded"

    rows = await events(committed, sid)
    steps = [e for e in rows if e.event_type in ("geo.step_started", "geo.step_ended")]
    assert steps, "no step rows"
    for e in steps:
        assert e.request_id == "req-geo-1" and e.org_id == org_id
        assert e.entity_type == "geo_gather" and e.entity_id == gid
        assert e.detail["gather_id"] == str(gid)
        assert (e.workflow_id, e.run_id, e.activity, e.attempt) == (
            f"public-geo-{gid}",
            "g1",
            "gather_public_geo",
            1,
        )
    ends = {
        (e.detail["step"], e.detail.get("source")): e
        for e in steps
        if e.event_type == "geo.step_ended"
    }
    attempt = ends[("gather_public_geo", None)]
    assert attempt.detail["level"] == "attempt" and attempt.detail["outcome"] == "ok"
    broken = ends[("imagery", "broken")]
    assert broken.detail["outcome"] == "failed" and broken.code == E.GEO_SOURCE_HTTP
    assert broken.detail["parent_step_id"] == attempt.detail["step_id"]
    # Every row the gather wrote (its own events too) carries the request.
    gather_rows = [e for e in rows if e.event_type.startswith("geo.")]
    assert {e.request_id for e in gather_rows} == {"req-geo-1"}
    async with session_scope(committed) as session:
        (incident,) = (await session.scalars(select(GeoIncident))).all()
        assert (incident.code, incident.source_id) == (E.GEO_SOURCE_HTTP, "broken")

    document = await trace(committed, sid)
    assert "worker_steps_not_recorded" not in codes(document, "gaps")
    assert "step_open" not in codes(document, "gaps")
    assert codes(document, "problems") == ["gather_source_failed"]
    failed = [
        e
        for e in document["entries"]
        if e["detail"].get("event") == "geo.step_ended" and e["status"] == "error"
    ]
    assert [e["name"] for e in failed] == ["imagery history broken 2018"] and failed[0][
        "org_id"
    ] == str(org_id)

    # A gather written before its steps were recorded still reports the gap.
    async with session_scope(committed) as session:
        session.add(
            GeoGather(
                study_id=sid,
                status="succeeded",
                pin_version=1,
                lat=LAT,
                lon=LON,
                started_at=attempt.created_at,
                finished_at=attempt.created_at,
            )
        )
    assert "worker_steps_not_recorded" in codes(await trace(committed, sid), "gaps")


# ------------------------------------------------------------------ a capture


async def test_a_capture_step_is_written_through_the_store_and_read_back(
    committed: Sessions,
) -> None:
    async with session_scope(committed) as session:
        study = await Factory(session).study()
        session.add(PropertyPin(study_id=study.id, address="1 Main St", source="engineer"))
        capture = PropertyCapture(study_id=study.id, status="running", pin_version=1)
        session.add(capture)
        await session.flush()
        sid, cid = study.id, capture.id
    store = PgCaptureStore(committed)
    steps = StepRecorder(store.record_step, WorkRef("capture", cid, sid))
    async with steps.step("view", label="aerial-close") as handle:
        handle.mark("failed", E.CAPTURE_BLANK_RENDER)
    rows = [e for e in await events(committed, sid) if e.event_type.startswith("capture.step")]
    assert [e.event_type for e in rows] == ["capture.step_started", "capture.step_ended"]
    assert rows[1].code == E.CAPTURE_BLANK_RENDER and rows[1].entity_id == cid
    document = await trace(committed, sid)
    [end] = [e for e in document["entries"] if e["detail"].get("event") == "capture.step_ended"]
    assert end["name"] == "view aerial-close" and end["status"] == "error"
    assert end["ids"]["capture_id"] == str(cid) and end["kind"] == "capture"
