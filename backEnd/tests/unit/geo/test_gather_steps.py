"""A gather's steps on the study's timeline (EVAL_REPORT 167, ``basis.worker.work_steps``).

The gatherer with the in-memory store and mocked servers (``test_gather``'s): every source it
reads is a step with a start row and an end row sharing a ``step_id``, naming the gather and
what it read, its outcome and its code; a source that fails is a ``failed`` step with the code
its incident carries; an exception that ends the gather ends its step as ``error``; a step row
that cannot be written never fails the gather; a gather run outside a worker attempt (no
study row to write on) writes nothing; lidar's sources are steps inside the lidar step.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from geotest_support import Router, jpeg, png

from basis.errors.codes import E
from basis.geo import lidar
from basis.geo.gather import GatherConfig
from basis.obs.logging import bound

from .test_gather import servers, setup

STARTED, ENDED = "geo.step_started", "geo.step_ended"


def pairs(steps: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Each step's end row, checked against its start row (same id, start first)."""
    starts: dict[str, int] = {}
    ended: list[dict[str, Any]] = []
    for i, (event, fields) in enumerate(steps):
        step_id = fields["detail"]["step_id"]
        if event == STARTED:
            assert step_id not in starts
            starts[step_id] = i
        else:
            assert event == ENDED and step_id in starts and starts[step_id] < i
            start = steps[starts[step_id]][1]
            assert fields["started_at"] == start["started_at"]
            assert fields["duration_ms"] >= 0
            ended.append(fields)
    assert len(ended) == len(starts), "a step started and never ended"
    return ended


def named(fields: dict[str, Any]) -> tuple[Any, ...]:
    d = fields["detail"]
    return (d["step"], d.get("view"), d.get("source"), d["outcome"], fields["code"])


async def test_every_source_read_is_a_step_naming_the_gather(tmp_path: Path) -> None:
    store, gatherer, gid, _ = setup(tmp_path, servers())
    assert await gatherer.run(gid) == "succeeded"
    ended = pairs(store.steps)
    assert [named(f) for f in ended] == [
        ("parcels", None, "parcels", "ok", None),
        ("imagery year", None, "state", "ok", None),
        ("imagery", "current", "state", "ok", None),
        ("imagery", "history", "naip-2018", "ok", None),
        ("imagery", "history", "naip-2016", "blank", None),
        ("imagery", "history", "state-2010", "ok", None),
        ("site check", None, None, "ok", None),
    ]
    for _event, fields in store.steps:
        assert fields["detail"]["gather_id"] == str(gid)
        assert fields["entity_type"] == "geo_gather" and fields["entity_id"] == gid
        # Not in an activity here: no Temporal ids, and no parent step.
        assert "activity_id" not in fields and "parent_step_id" not in fields["detail"]


async def test_a_failed_source_is_a_failed_step_with_its_incidents_code(tmp_path: Path) -> None:
    router = Router()
    router.on("state.test/index/query", httpx.Response(500))
    router.on("state.test/Latest", httpx.Response(503))
    router.on("state.test/Y2010", png(64, 64, transparent=True))
    router.on("naip.test/N2020", jpeg(16, 16))
    router.on("parcels.test", {"features": []})
    store, gatherer, gid, _ = setup(
        tmp_path, router, GatherConfig(extent_m=9.6, max_px=64, history=False, lidar=False)
    )
    assert await gatherer.run(gid) == "succeeded"
    ended = pairs(store.steps)
    found = [named(f) for f in ended]
    assert ("imagery", "current", "state", "failed", E.GEO_SOURCE_HTTP) in found
    assert ("imagery", "current", "naip-2020", "ok", None) in found
    assert ("parcels", None, "parcels", "none", E.GEO_NO_PARCEL) in found
    # The year query's failure is a step of its own; the gather went on with the entry's year.
    [year] = [f for f in ended if f["detail"]["step"] == "imagery year"]
    assert year["detail"]["outcome"] == "failed" and year["code"] is not None
    # The incident and the step say the same thing.
    (incident,) = store.incidents
    assert incident.code == E.GEO_SOURCE_HTTP and incident.source_id == "state"


async def test_an_exception_that_ends_the_gather_ends_its_step_as_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, gatherer, gid, storage = setup(tmp_path, servers())

    async def broken(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(storage, "put", broken)
    with pytest.raises(OSError):
        await gatherer.run(gid)
    ended = pairs(store.steps)
    last = ended[-1]
    assert last["detail"]["step"] == "imagery" and last["detail"]["outcome"] == "error"
    assert last["detail"]["error"] == "OSError"  # the message only on the log line


async def test_a_step_row_that_cannot_be_written_never_fails_the_gather(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store, gatherer, gid, _ = setup(tmp_path, servers())

    async def refuse(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("database unavailable")

    store.record_step = refuse  # type: ignore[method-assign]
    assert await gatherer.run(gid) == "succeeded"
    assert len(store.views) == 3
    assert [r for r in caplog.records if r.getMessage() == "could not record the step event"]


async def test_a_gather_in_a_worker_attempt_names_the_attempt_as_its_parent(
    tmp_path: Path,
) -> None:
    store, gatherer, gid, _ = setup(tmp_path, servers())
    with bound(work_step_id="attempt-step"):
        await gatherer.run(gid)
    assert {f["detail"].get("parent_step_id") for _e, f in store.steps} == {"attempt-step"}


async def test_lidars_sources_are_steps_inside_the_lidar_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(lidar, "summarize", none)
    config = GatherConfig(extent_m=9.6, max_px=64, history=False, lidar=True)
    store, gatherer, gid, _ = setup(tmp_path, servers(), config)
    await gatherer.run(gid)
    ended = pairs(store.steps)
    [outer] = [f for f in ended if f["detail"]["step"] == "lidar"]
    inner = [f for f in ended if f["detail"]["step"] == "lidar source"]
    assert inner and all(f["detail"]["parent_step_id"] == outer["detail"]["step_id"] for f in inner)
    assert inner[0]["code"] == E.GEO_NO_LIDAR and inner[0]["detail"]["outcome"] == "none"
    assert outer["detail"]["outcome"] == "none"


async def test_a_gather_that_has_ended_writes_no_step(tmp_path: Path) -> None:
    store, gatherer, gid, _ = setup(tmp_path, servers())
    await gatherer.run(gid)
    before = len(store.steps)
    assert await gatherer.run(gid) == "succeeded"  # ended: left alone
    assert await gatherer.run(uuid.uuid4()) == "missing"
    assert len(store.steps) == before
