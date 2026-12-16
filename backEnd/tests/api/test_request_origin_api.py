"""The API hands its request id and the signed-in user to the workflow (EVAL_REPORT 166).

``POST .../start``, ``.../restart``, ``.../cancel`` and ``.../retry`` with a fake Temporal
(``workflowtest_support.FakeWorkflowService``): the start's input names the request
(``X-Request-Id``, the one the client sent or the one the API made and answered with) and its
user; a cancellation and a retry name theirs; a decision's outbox message carries its request
and the relay puts it on the decision it delivers. The real Temporal side is
``tests/lifecycle/test_request_origin.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from apitest_support import Api, FakeVerifier, Seed, api_settings, build_api_app
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from workflowtest_support import FakeWorkflowService

from basis.db.enums import Stage
from basis.db.models import OutboxMessage
from basis.relay.delivery import decision_from_payload
from basis.storage import LocalStorage
from basis.workflow.contracts import RetryRequest, StudyStatusView
from basis.workflow.origin import Origin

pytestmark = pytest.mark.integration

PDF = b"%PDF-1.7\n" + b"appraisal body " * 50


@pytest.fixture
def workflows() -> FakeWorkflowService:
    return FakeWorkflowService()


@pytest.fixture
def api_app(
    database_url: str,
    sessionmaker: async_sessionmaker[AsyncSession],
    storage: LocalStorage,
    verifier: FakeVerifier,
    workflows: FakeWorkflowService,
) -> FastAPI:
    return build_api_app(api_settings(database_url), sessionmaker, storage, verifier, workflows)


async def ready_study(api: Api, storage: LocalStorage, uid: str = "alice") -> str:
    from test_workflow_routes import ready_study as ready

    return await ready(api, storage, uid)


async def test_the_start_names_its_request_and_its_user(
    api: Api, seed: Seed, storage: LocalStorage, workflows: FakeWorkflowService
) -> None:
    sid = await ready_study(api, storage)
    alice = await seed.user("alice")
    response = await api.post(
        "alice", f"/v1/studies/{sid}/start", headers={"X-Request-Id": "req-start-from-client"}
    )
    assert response.status_code == 202, response.text
    (started,) = workflows.start_calls
    assert (started.request_id, started.requested_by) == ("req-start-from-client", str(alice.id))


async def test_a_start_without_a_client_id_names_the_one_the_api_answered_with(
    api: Api, seed: Seed, storage: LocalStorage, workflows: FakeWorkflowService
) -> None:
    sid = await ready_study(api, storage)
    response = await api.post("alice", f"/v1/studies/{sid}/start")
    assert response.status_code == 202, response.text
    (started,) = workflows.start_calls
    assert started.request_id == response.headers["X-Request-Id"]
    assert uuid.UUID(started.request_id)  # made by the API


async def test_cancel_and_retry_name_their_own_request(
    api: Api, seed: Seed, storage: LocalStorage, workflows: FakeWorkflowService
) -> None:
    sid = await ready_study(api, storage)
    alice = str((await seed.user("alice")).id)
    assert (await api.post("alice", f"/v1/studies/{sid}/start")).status_code == 202
    execution = workflows.executions[f"study-{sid}"]
    execution.view = StudyStatusView(
        stage="extracting", revision=1, failed_stage="extracting", failure="x"
    )
    retried = await api.post(
        "alice", f"/v1/studies/{sid}/retry", headers={"X-Request-Id": "req-retry"}
    )
    assert retried.status_code == 202, retried.text
    assert execution.retry_requests == [RetryRequest(request_id="req-retry", user_id=alice)]
    cancelled = await api.post(
        "alice",
        f"/v1/studies/{sid}/cancel",
        {"reason": "client withdrew"},
        headers={"X-Request-Id": "req-cancel"},
    )
    assert cancelled.status_code == 202, cancelled.text
    assert execution.cancel_reasons == ["client withdrew"]  # the engineer's reason, as before
    assert execution.cancel_origins == [Origin(kind="api", request_id="req-cancel", user_id=alice)]


async def test_a_restart_names_its_request(
    api: Api, seed: Seed, storage: LocalStorage, workflows: FakeWorkflowService
) -> None:
    sid = await ready_study(api, storage)
    alice = str((await seed.user("alice")).id)
    assert (await api.post("alice", f"/v1/studies/{sid}/start")).status_code == 202
    workflows.executions[f"study-{sid}"].status = "CANCELED"
    response = await api.post(
        "alice", f"/v1/studies/{sid}/restart", headers={"X-Request-Id": "req-restart"}
    )
    assert response.status_code == 202, response.text
    (restarted,) = workflows.restart_calls
    assert (restarted.request_id, restarted.requested_by) == ("req-restart", alice)


async def test_a_decision_carries_its_request_through_the_outbox_to_the_workflow(
    api: Api, seed: Seed, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    study = await api.create_study("alice")
    await seed.stage(study["id"], Stage.APPRAISAL_REVIEW, 1)
    response = await api.post(
        "alice",
        f"/v1/studies/{study['id']}/decisions",
        {"stage": "appraisal_review", "revision": 1, "decision": "approve"},
        headers={"X-Request-Id": "req-approve"},
    )
    assert response.status_code == 202, response.text
    async with sessionmaker() as session:
        (signal,) = (await session.scalars(select(OutboxMessage))).all()
    assert signal.payload["request_id"] == "req-approve"
    _, decision = decision_from_payload(dict(signal.payload))
    assert decision.request_id == "req-approve"
    assert decision.reviewer_id == str((await seed.user("alice")).id)


def test_a_decision_queued_before_the_change_is_delivered_without_a_request() -> None:
    payload = {
        "study_id": str(uuid.uuid4()),
        "workflow_id": "study-x",
        "review_id": str(uuid.uuid4()),
        "stage": "appraisal_review",
        "revision": 1,
        "decision": "approve",
        "to_stage": "rooms_review",
        "new_revision": 1,
        "reviewer_id": str(uuid.uuid4()),
        "submitted_at": datetime.now(UTC).isoformat(),
        "corrections": [],
    }
    assert decision_from_payload(payload)[1].request_id is None
