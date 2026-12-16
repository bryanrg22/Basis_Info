"""Fixtures for the StudyWorkflow lifecycle tests (S2_SPEC section 9, BUILD_PLAN 6.3).

* ``temporal_env``: one time-skipping Temporal test server per session
  (``WorkflowEnvironment.start_time_skipping``; the x64 binary runs under Rosetta on
  Apple Silicon), with the pydantic data converter and the custom search attributes
  registered. Session-scoped, so every test module here runs on the session event loop
  (``pytestmark = pytest.mark.asyncio(loop_scope="session")``).
* ``lifecycle_engine``: one engine on the session's Postgres container (shared with the
  other suites through ``database_url``), pool large enough for parallel photo activities.
* ``harness``: per test; truncates every table first, seeds the published test reference
  corpus (``seed_reference_corpus``: one chunk per rules-table citation page, so rule
  assets get verified citations as in production), builds the real activities bound to
  a :class:`~basis.activities.deps.Deps` with a temporary ``LocalStorage`` and the
  mirrored in-memory chunk store, gives the test its own task queue, and terminates its
  workflows afterwards.
* ``isolated_harness``: the same on a time-skipping server of its own, for tests that move
  the clock with ``env.sleep``. Observed: after a test stops its worker while a workflow
  is mid-activity, the shared test server stops skipping time and ``env.sleep`` times out
  (even once that workflow is terminated), so clock-driven tests do not share a server.
* Every test here is rerun once if, and only if, it failed with Temporal's deadlock timer
  (``TMPRL1101``), which a CPU-starved runner trips with no code at fault
  (``deadlock_rerun.py`` has the measurements and why not ``debug_mode`` or a query retry).
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import pytest_asyncio
from dbtest_support import db_settings, truncate_all
from deadlock_rerun import mark_deadlock_reruns
from lifecycle_support import REVIEWER_ID, Harness
from lifecycletest_support import make_deps, seed_reference_corpus
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from basis.db.engine import create_engine
from basis.db.models import User
from basis.db.session import create_sessionmaker, session_scope
from basis.storage import LocalStorage
from basis.worker.search_attributes import ensure_search_attributes

# ``tests/api`` on ``sys.path`` so ``apitest_support`` (the API client over the test server's
# Temporal client, ``test_archive_rule.py``) imports when this directory runs on its own, as
# ``tests/integration/api/conftest.py`` does.
API_TESTS = str(Path(__file__).resolve().parents[1] / "api")
if API_TESTS not in sys.path:
    sys.path.insert(0, API_TESTS)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    mark_deadlock_reruns(items)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    env = await start_env()
    try:
        yield env
    finally:
        await env.shutdown()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def lifecycle_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(db_settings(database_url, db_pool_size=20))
    try:
        yield engine
    finally:
        await engine.dispose()


async def start_env() -> WorkflowEnvironment:
    env = await WorkflowEnvironment.start_time_skipping(data_converter=pydantic_data_converter)
    await ensure_search_attributes(env.client)
    return env


@asynccontextmanager
async def make_harness(
    env: WorkflowEnvironment, engine: AsyncEngine, database_url: str, tmp_path: Path
) -> AsyncIterator[Harness]:
    await truncate_all(engine)
    sessionmaker = create_sessionmaker(engine)
    async with session_scope(sessionmaker) as session:
        session.add(
            User(id=REVIEWER_ID, firebase_uid="harness-reviewer", email="reviewer@example.test")
        )
    settings = db_settings(database_url)
    store = await seed_reference_corpus(sessionmaker)
    deps = make_deps(sessionmaker, LocalStorage(tmp_path / "storage"), settings, chunk_store=store)
    harness = Harness(env=env, sessionmaker=sessionmaker, deps=deps, settings=settings)
    try:
        yield harness
    finally:
        await harness.cleanup()


@pytest_asyncio.fixture(loop_scope="session")
async def harness(
    temporal_env: WorkflowEnvironment,
    lifecycle_engine: AsyncEngine,
    database_url: str,
    tmp_path: Path,
) -> AsyncIterator[Harness]:
    async with make_harness(temporal_env, lifecycle_engine, database_url, tmp_path) as harness:
        yield harness


@pytest_asyncio.fixture(loop_scope="session")
async def isolated_harness(
    lifecycle_engine: AsyncEngine, database_url: str, tmp_path: Path
) -> AsyncIterator[Harness]:
    env = await start_env()
    try:
        async with make_harness(env, lifecycle_engine, database_url, tmp_path) as harness:
            yield harness
    finally:
        await env.shutdown()
