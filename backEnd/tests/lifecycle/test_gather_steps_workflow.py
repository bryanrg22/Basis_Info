"""The geo worker as it is built (``build_geo_worker``) running ``PublicGeoWorkflow`` on the
time-skipping server, against PostgreSQL and mocked public servers (EVAL_REPORT 167).

* A gather that succeeds: the worker's interceptor makes the attempt a step with Temporal's own
  ids for it (the gather's workflow id, the run, ``gather_public_geo``, attempt 1); each source is
  a step inside it; every row carries the request that asked for the gather and the study's
  firm; the trace reads the steps and no longer says ``worker_steps_not_recorded``.
* A gather whose step breaks on every attempt: three attempt steps end ``error`` with their
  attempt numbers, the fail activity's attempt is a step of its own, the gather is ``failed``;
  the trace reports each failed attempt (open: none ended ok) and the gather's failure.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from dbtest_support import Factory, db_settings, truncate_all
from geotest_support import Router, jpeg, source
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import ExecuteActivityInput

from basis.audit import trace_console
from basis.capture.contracts import CaptureInput
from basis.capture.pg_store import PgCaptureStore
from basis.capture.worker import build_capture_worker
from basis.db.models import GeoGather, PropertyPin, StudyEvent
from basis.db.repositories.public_geo import PublicGeoRepository
from basis.db.session import create_sessionmaker, session_scope
from basis.geo import lidar, shell, step_pictures
from basis.geo.contracts import GEO_WORKFLOW, GatherInput, GatherResult, geo_workflow_id
from basis.geo.gather import GatherConfig, Gatherer
from basis.geo.pg_store import PgGeoStore
from basis.geo.worker import build_geo_worker
from basis.obs.logging import bound
from basis.pictures import Pictures
from basis.pictures.pg_store import pg_picture_sink, study_pictures
from basis.storage import LocalStorage
from basis.worker.work_steps import WorkStepInterceptor, pg_resolver, work_of

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

LAT, LON = 41.60, -93.60
SOURCES = [source(id="good", url="https://good.test/ImageServer", year=2020)]


def router() -> Router:
    routes = Router()
    routes.on("good.test", jpeg(64, 64))
    return routes


async def run_gather(
    env: WorkflowEnvironment,
    engine: AsyncEngine,
    database_url: str,
    tmp_path: Path,
    *,
    broken: bool,
    pictures: bool = False,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, GatherResult]:
    await truncate_all(engine)
    sm = create_sessionmaker(engine)
    async with session_scope(sm) as session:
        study = await Factory(session).study()
        pin = PropertyPin(study_id=study.id, lat=LAT, lon=LON, source="engineer", version=1)
        session.add(pin)
        await session.flush()
        with bound(request_id="req-geo-7"):
            row = await PublicGeoRepository(session).create_gather(
                study.id, user_id=study.created_by, pin=pin
            )
        sid, org_id, gid = study.id, study.org_id, row.id
    store = PgGeoStore(sm)

    def gatherer(_heartbeat: Any) -> Gatherer:
        made = Gatherer(
            store,
            LocalStorage(tmp_path),
            "test-bucket",
            router().client(retries=0),
            config=GatherConfig(
                extent_m=60 if pictures else 9.6,
                max_px=64,
                lidar=pictures,
                shell=pictures,
                history=False,
            ),
            sources=SOURCES,
            pictures=Pictures(LocalStorage(tmp_path), pg_picture_sink(sm)) if pictures else None,
        )
        if broken:

            async def run(_gather_id: uuid.UUID) -> str:
                raise RuntimeError("the gather broke [BASIS-GEO-005]")

            made.run = run  # type: ignore[method-assign]
        return made

    settings = db_settings(database_url, geo_task_queue=f"geo-steps-{uuid.uuid4()}")
    worker = build_geo_worker(env.client, settings, store, gatherer, resolve=pg_resolver(sm))
    async with worker:
        result = await env.client.execute_workflow(
            GEO_WORKFLOW,
            GatherInput(gather_id=str(gid)),
            id=geo_workflow_id(str(gid)),
            task_queue=settings.geo_task_queue,
            result_type=GatherResult,
        )
    return sid, org_id, gid, result


async def step_rows(engine: AsyncEngine, sid: uuid.UUID) -> list[StudyEvent]:
    async with session_scope(create_sessionmaker(engine)) as session:
        stmt = (
            select(StudyEvent)
            .where(StudyEvent.study_id == sid, StudyEvent.event_type.like("geo.step_%"))
            .order_by(StudyEvent.seq)
        )
        return list((await session.scalars(stmt)).all())


async def trace(engine: AsyncEngine, sid: uuid.UUID) -> dict[str, Any]:
    rows = await trace_console.load(create_sessionmaker(engine), sid)
    assert rows is not None
    return await trace_console.document_for(rows, None, verify=False, payloads=False)


async def test_a_gather_through_the_built_worker_records_its_steps(
    temporal_env: WorkflowEnvironment,
    lifecycle_engine: AsyncEngine,
    database_url: str,
    tmp_path: Path,
) -> None:
    sid, org_id, gid, result = await run_gather(
        temporal_env, lifecycle_engine, database_url, tmp_path, broken=False
    )
    assert result.status == "succeeded"
    rows = await step_rows(lifecycle_engine, sid)
    [attempt_end] = [
        e for e in rows if e.event_type == "geo.step_ended" and e.detail.get("level") == "attempt"
    ]
    assert attempt_end.workflow_id == geo_workflow_id(str(gid)) and attempt_end.run_id
    assert (attempt_end.activity, attempt_end.attempt) == ("gather_public_geo", 1)
    assert attempt_end.detail["outcome"] == "ok"
    inner = [e for e in rows if e.detail.get("level") != "attempt"]
    assert {e.detail["step"] for e in inner} == {"imagery", "site check"}
    assert {e.detail["parent_step_id"] for e in inner} == {attempt_end.detail["step_id"]}
    assert {(e.request_id, e.org_id, e.entity_id) for e in rows} == {("req-geo-7", org_id, gid)}
    document = await trace(lifecycle_engine, sid)
    assert "worker_steps_not_recorded" not in [g["code"] for g in document["gaps"]]
    assert "step_open" not in [g["code"] for g in document["gaps"]]


async def test_the_built_geo_worker_keeps_a_picture_of_every_lidar_step(
    temporal_env: WorkflowEnvironment,
    lifecycle_engine: AsyncEngine,
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EVAL_REPORT 170: through the worker as built, the lidar walk's pictures are rows of the
    gather's study, each file in storage, and the trace lists them with no picture gap."""
    from tests.unit.geo.test_gather import shell_points

    async def found(*_a: Any, **_k: Any) -> lidar.LidarSummary:
        b = lidar.Building(200.0, 8.0, 8.5, 5.0, 100.0, 900, 0.0, 60)
        return lidar.LidarSummary("P_2018", 2018, "u", 10, 100.0, 0.1, 9, 10, b, 1, 5)

    async def read(
        _c: Any, lon: float, lat: float, box: Any, *, max_nodes: int
    ) -> shell.PointsRead | None:
        return shell.PointsRead(shell_points(lon, lat), "P_2018", "u", 3, 1234, ())

    monkeypatch.setattr(lidar, "summarize", found)
    monkeypatch.setattr(shell, "read_points", read)
    sid, _org, gid, result = await run_gather(
        temporal_env, lifecycle_engine, database_url, tmp_path, broken=False, pictures=True
    )
    assert result.status == "succeeded"
    async with session_scope(create_sessionmaker(lifecycle_engine)) as session:
        rows = await study_pictures(session, sid)
    assert [r.label for r in rows] == ["points", *(slug for _, _, slug in step_pictures.STEPS)]
    assert {(r.work_id, r.status) for r in rows} == {(gid, "saved")}
    storage = LocalStorage(tmp_path)
    for row in rows:
        assert row.uri is not None and storage.path_for(row.uri).is_file()
    document = await trace(lifecycle_engine, sid)
    assert document["pictures"]["saved"] == len(rows)
    assert "picture_not_saved" not in [g["code"] for g in document["gaps"]]


async def test_a_gather_that_breaks_on_every_attempt_shows_each_attempt(
    temporal_env: WorkflowEnvironment,
    lifecycle_engine: AsyncEngine,
    database_url: str,
    tmp_path: Path,
) -> None:
    sid, _org, gid, result = await run_gather(
        temporal_env, lifecycle_engine, database_url, tmp_path, broken=True
    )
    assert result.status == "failed"
    rows = await step_rows(lifecycle_engine, sid)
    ends = [e for e in rows if e.event_type == "geo.step_ended"]
    gathers = [e for e in ends if e.activity == "gather_public_geo"]
    assert [(e.attempt, e.detail["outcome"], e.code) for e in gathers] == [
        (1, "error", "BASIS-GEO-005"),
        (2, "error", "BASIS-GEO-005"),
        (3, "error", "BASIS-GEO-005"),
    ]
    assert [e.activity for e in ends if e not in gathers] == ["fail_public_geo"]
    async with session_scope(create_sessionmaker(lifecycle_engine)) as session:
        row = await session.get(GeoGather, gid)
        assert row is not None and row.status == "failed"
    document = await trace(lifecycle_engine, sid)
    failed = next(p for p in document["problems"] if p["code"] == "step_failed")
    assert failed["count"] == 3 and failed["open"] == 3
    assert "gather_failed" in [p["code"] for p in document["problems"]]


async def test_the_capture_worker_as_built_records_its_steps(
    temporal_env: WorkflowEnvironment, lifecycle_engine: AsyncEngine, database_url: str
) -> None:
    """The capture worker is not run here (a browser); what it is built with is: the step
    interceptor writing through the capture store, and an input it can read the capture from."""
    store = PgCaptureStore(create_sessionmaker(lifecycle_engine))
    settings = db_settings(database_url, capture_task_queue=f"capture-steps-{uuid.uuid4()}")
    resolve = pg_resolver(create_sessionmaker(lifecycle_engine))
    worker = build_capture_worker(
        temporal_env.client, settings, store, lambda *_a: None, resolve=resolve
    )
    [interceptor] = [
        i for i in worker.config()["interceptors"] if isinstance(i, WorkStepInterceptor)
    ]
    assert interceptor._sink == store.record_step and interceptor._resolve is resolve
    capture_id = uuid.uuid4()
    arg = ExecuteActivityInput(
        fn=lambda: None, args=[CaptureInput(capture_id=str(capture_id))], executor=None, headers={}
    )
    assert work_of(arg) == ("capture", capture_id)
