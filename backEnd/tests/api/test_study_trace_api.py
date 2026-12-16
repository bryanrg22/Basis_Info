"""``GET /v1/ops/studies/{id}/trace``: one study's whole trace for Basis developers
(docs/api/STUDY_TRACE.md, EVAL_REPORT 164).

* An operator who is not a member of the firm reads the firm's study: the document is the
  builder's (``StudyTraceOut``), never cached, paged by ``limit`` and ``cursor`` or streamed
  as lines; ``verify`` opens the stored files, ``payloads`` inlines the page's prompts and
  answers within the caps.
* Every open is recorded before anything is read: one ``operator.trace_accessed`` row on the
  study's timeline (the operator, the reason, what was asked for), which the firm sees and
  which is in the trace itself. A refused open records nothing.
* Developers only: a firm role, owner included, never grants it, and no route outside
  ``/v1/ops`` serves a trace.
* What the firm's own routes answered before still stands: ``/timeline/steps``, ``/audit``,
  ``/spend`` and ``/calls`` are unchanged by an open, and ``/timeline`` gains exactly the
  access row.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from apitest_support import (
    BASE_URL,
    Api,
    FakeVerifier,
    Seed,
    api_settings,
    build_api_app,
    operations,
)
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tracetest_support import TraceSeed, clean_study, persist

from basis.api.routes.study_trace import ACCESS_EVENT, MAX_PAGE
from basis.api.schemas.study_trace import StudyTraceOut
from basis.db.enums import OrgRole, Stage
from basis.db.models import Study, StudyEvent
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

OPERATOR = "ops-admin"
REASON = "support: the export never arrived"
Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
def ops_app(
    database_url: str, sessionmaker: Sessions, storage: LocalStorage, verifier: FakeVerifier
) -> FastAPI:
    return build_api_app(
        api_settings(database_url, ops_operator_uids=(OPERATOR,)), sessionmaker, storage, verifier
    )


@pytest.fixture
async def ops(ops_app: FastAPI) -> AsyncIterator[Api]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ops_app), base_url=BASE_URL
    ) as client:
        yield Api(client)


def trace_path(study_id: str) -> str:
    return f"/v1/ops/studies/{study_id}/trace"


async def opened(ops: Api, study_id: str, **params: Any) -> dict[str, Any]:
    response = await ops.get(OPERATOR, trace_path(study_id), params={"reason": REASON, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def accesses(sessionmaker: Sessions, study_id: str) -> list[StudyEvent]:
    async with sessionmaker() as session:
        stmt = (
            select(StudyEvent)
            .where(StudyEvent.study_id == uuid.UUID(study_id))
            .where(StudyEvent.event_type == ACCESS_EVENT)
            .order_by(StudyEvent.seq)
        )
        return list((await session.scalars(stmt)).all())


async def firm_study(
    api: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> tuple[str, TraceSeed]:
    """Alice's firm's study, finished two hours ago: a photo, one step with one call, a
    review, an export, a signature, and every stored file in storage. Alice owns the firm
    (so her firm's routes serve the study); the operator is not a member."""
    rows = clean_study("alice", t0=datetime.now(UTC) - timedelta(hours=2))
    await persist(sessionmaker, rows, storage=storage)
    await seed.member(rows.org.id, "alice", OrgRole.OWNER, own_firm=False)
    return str(rows.study.id), rows


# ------------------------------------------------------------------ the read


async def test_an_operator_reads_a_firms_study_trace(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, rows = await firm_study(api, seed, sessionmaker, storage)
    response = await ops.get(OPERATOR, trace_path(sid), params={"reason": REASON, "verify": True})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    body = response.json()
    StudyTraceOut.model_validate(body)
    assert body["schema_version"] == 1
    assert body["study"]["id"] == sid and body["study"]["name"] == "Harbor House"
    assert body["study"]["org"] == {"id": str(rows.org.id), "name": "Acme Engineering"}
    assert body["study"]["created_by"]["display"] == "Alice"
    names = [e["name"] for e in body["entries"]]
    assert names[0] == "study.created" and names[-1] == ACCESS_EVENT  # its own open is in it
    assert "chat gpt-test" in names and "export.written" in names and "report.signed" in names
    [call] = [e for e in body["entries"] if e["kind"] == "model_call"]
    assert call["depth"] == 1 and call["detail"]["provider"] == "openai"  # operators may see it
    assert call["detail"]["cost_usd"] == "0.012500"
    assert body["totals"]["study"]["model_calls"] == 1
    assert body["verdict"]["files_checked"] is True and body["verdict"]["healthy"] is True
    assert body["next_cursor"] is None and body["payloads"]["requested"] is False
    # Without verify the same study is never complete.
    plain = await opened(ops, sid)
    assert plain["verdict"]["complete"] is False and plain["verdict"]["files_checked"] is False
    assert "files_not_checked" in {g["code"] for g in plain["gaps"]}


async def test_what_is_broken_in_storage_is_in_the_operators_answer(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, rows = await firm_study(api, seed, sessionmaker, storage)
    before = await opened(ops, sid, verify=True)
    assert "file_missing" not in {g["code"] for g in before["gaps"]}
    call = rows.calls[0]
    assert call.request_uri and call.response_uri
    storage.path_for(call.request_uri).unlink()
    storage.path_for(call.response_uri).write_bytes(b'{"output": "rewritten"}')
    body = await opened(ops, sid, verify=True)
    found = {g["code"]: g for g in body["gaps"]}
    assert (
        found["file_missing"]["items"][0]["reason"]
        == f"request {call.request_uri} is not in storage"
    )
    assert (
        call.response_sha256
        and call.response_sha256 in (found["file_hash_mismatch"]["items"][0]["reason"])
    )
    assert body["verdict"]["complete"] is False
    # The hash is checked when payloads are read, with or without verify.
    with_payloads = await opened(ops, sid, payloads=True)
    assert {"file_missing", "file_hash_mismatch"} <= {g["code"] for g in with_payloads["gaps"]}
    [entry] = [e for e in with_payloads["entries"] if e["kind"] == "model_call"]
    request, response = entry["detail"]["files"]
    assert request["check"] == "missing" and request["payload"]["included"] is False
    assert response["check"] == "mismatch"
    assert response["payload"]["content"] == {"output": "rewritten"}
    assert with_payloads["payloads"]["missing"] == 1 and with_payloads["payloads"]["included"] == 1


async def test_payloads_are_inlined_for_the_pages_calls_only(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    body = await opened(ops, sid, payloads=True)
    [call] = [e for e in body["entries"] if e["kind"] == "model_call"]
    request, response = call["detail"]["files"]
    assert request["payload"]["content"] == {
        "messages": [{"role": "user", "content": "count the doors"}]
    }
    assert response["payload"]["content"] == {"output": "3 doors"}
    assert (request["check"], response["check"]) == ("ok", "ok")
    assert body["payloads"]["included"] == 2 and body["payloads"]["max_bytes_each"] == 256 * 1024
    # A page the call is not on reads no payload at all.
    first = await opened(ops, sid, payloads=True, limit=2)
    assert [e["kind"] for e in first["entries"]] == ["user_action", "input"]
    assert first["payloads"] == {**first["payloads"], "requested": True, "included": 0, "bytes": 0}

    def unopened(document: dict[str, Any]) -> str:
        [gap] = [g for g in document["gaps"] if g["code"] == "files_not_checked"]
        return str(gap["items"][0]["reason"])

    # Only the page's payload files are opened: none for that page, the call's two for the
    # page the call is on (the upload, the export's three and the signed report stay closed).
    assert unopened(first).startswith("7 of the 7 stored files")
    assert unopened(body).startswith("5 of the 7 stored files")


async def test_pages_cover_every_entry_once_with_the_whole_traces_totals(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    whole = await opened(ops, sid)
    count = len(whole["entries"])
    seen: list[dict[str, Any]] = []
    cursor: int | None = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 5}
        if cursor is not None:
            params["cursor"] = cursor
        body = await opened(ops, sid, **params)
        pages += 1
        seen += body["entries"]
        # Each read is itself recorded, so the trace grows by one entry a page.
        assert body["totals"]["study"]["entries"] == count + pages
        cursor = body["next_cursor"]
        if cursor is None:
            break
        assert len(body["entries"]) == 5 and cursor == body["entries"][-1]["seq"]
    assert [e["seq"] for e in seen] == list(range(1, len(seen) + 1))
    assert len(seen) == count + pages
    assert [e["name"] for e in seen[:count]] == [e["name"] for e in whole["entries"]]


async def test_ndjson_streams_a_head_line_and_one_line_an_entry(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    response = await ops.get(
        OPERATOR, trace_path(sid), params={"reason": REASON, "format": "ndjson", "limit": 1}
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["cache-control"] == "no-store"
    lines = [json.loads(line) for line in response.text.splitlines()]
    head, entries = lines[0], lines[1:]
    assert head["record"] == "head" and "entries" not in head
    assert head["verdict"]["complete"] is False and head["gaps"] and head["not_checked"]
    assert head["totals"]["study"]["entries"] == len(entries)  # the whole trace: limit is json's
    assert {line["record"] for line in entries} == {"entry"}
    assert [line["seq"] for line in entries] == list(range(1, len(entries) + 1))
    assert entries[-1]["name"] == ACCESS_EVENT


# ------------------------------------------------------------------ the access record


async def test_every_open_is_recorded_and_the_firm_sees_it(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    await ops.get(
        OPERATOR,
        trace_path(sid),
        params={"reason": f"  {REASON} ", "verify": True, "payloads": True, "limit": 50},
    )
    response = await ops.get(
        OPERATOR, trace_path(sid), params={"reason": REASON, "format": "ndjson", "cursor": "7"}
    )
    assert response.status_code == 200
    operator = await seed.user(OPERATOR, own_firm=False)
    first, second = await accesses(sessionmaker, sid)
    assert (first.actor_type, first.actor_id) == ("operator", operator.id)
    assert (first.entity_type, first.entity_id) == ("study", uuid.UUID(sid))
    assert first.revision == 1 and first.stage == Stage.COMPLETED
    assert first.detail == {
        "reason": REASON,
        "verify": True,
        "payloads": True,
        "format": "json",
        "limit": 50,
        "cursor": None,
    }
    assert second.detail == {
        "reason": REASON,
        "verify": False,
        "payloads": False,
        "format": "ndjson",
        "limit": None,
        "cursor": 7,
    }
    # The firm reads both on its own timeline.
    timeline = (await api.get("alice", f"/v1/studies/{sid}/timeline")).json()
    seen = [e for e in timeline["items"] if e["event_type"] == ACCESS_EVENT]
    assert [e["actor_type"] for e in seen] == ["operator", "operator"]
    assert seen[0]["detail"]["reason"] == REASON


@pytest.mark.parametrize(
    ("params", "status"),
    [
        ({}, 422),
        ({"reason": "no"}, 422),
        ({"reason": "   "}, 422),
        ({"reason": "x" * 301}, 422),
        ({"reason": REASON, "limit": 0}, 422),
        ({"reason": REASON, "limit": MAX_PAGE + 1}, 422),
        ({"reason": REASON, "format": "csv"}, 422),
        ({"reason": REASON, "cursor": "not-a-number"}, 422),
        ({"reason": REASON, "verify": "perhaps"}, 422),
    ],
)
async def test_a_refused_open_records_nothing(
    api: Api,
    ops: Api,
    seed: Seed,
    sessionmaker: Sessions,
    storage: LocalStorage,
    params: dict[str, Any],
    status: int,
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    response = await ops.get(OPERATOR, trace_path(sid), params=params)
    assert response.status_code == status, response.text
    assert await accesses(sessionmaker, sid) == []


async def test_an_unknown_study_is_404_and_nothing_is_recorded(
    ops: Api, sessionmaker: Sessions
) -> None:
    unknown = str(uuid.uuid4())
    response = await ops.get(OPERATOR, trace_path(unknown), params={"reason": REASON})
    assert response.status_code == 404 and response.json()["code"] == E.STUDY_NOT_FOUND
    assert await accesses(sessionmaker, unknown) == []


# ------------------------------------------------------------------ developers only


async def test_no_firm_role_opens_a_trace(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)
    await api.create_study("bob", "Another firm")
    for uid in ("alice", "bob"):  # the study's own firm owner, and another firm's
        for client in (api, ops):
            response = await client.get(uid, trace_path(sid), params={"reason": REASON})
            assert response.status_code == 403, (uid, response.text)
            assert response.json()["code"] == E.API_NOT_OPERATOR
            assert "Harbor House" not in response.text
    # An operator on a deployment that names no operators is nobody.
    response = await api.get(OPERATOR, trace_path(sid), params={"reason": REASON})
    assert response.status_code == 403
    unsigned = await ops.client.get(trace_path(sid), params={"reason": REASON})
    assert unsigned.status_code == 401
    assert await accesses(sessionmaker, sid) == []


def test_no_route_outside_ops_serves_a_trace(ops_app: FastAPI) -> None:
    served = [(method, path) for method, path in operations(ops_app) if "trace" in path]
    assert served == [("GET", "/v1/ops/studies/{study_id}/trace")]


# ------------------------------------------------------------------ the purged study


async def test_a_purged_studys_trace_says_its_files_are_gone(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, rows = await firm_study(api, seed, sessionmaker, storage)
    # What the retention purge does: everything under the study but its exports goes.
    call = rows.calls[0]
    for uri in (call.request_uri, call.response_uri, rows.documents[0].gcs_uri):
        assert uri is not None
        storage.path_for(uri).unlink()
    async with session_scope(sessionmaker) as session:
        study = await session.get(Study, uuid.UUID(sid))
        assert study is not None
        study.purged_at = datetime.now(UTC)
    body = await opened(ops, sid, verify=True, payloads=True)
    codes = {g["code"] for g in body["gaps"]}
    assert "files_purged" in codes and "file_missing" not in codes
    assert body["study"]["purged_at"] is not None
    [entry] = [e for e in body["entries"] if e["kind"] == "model_call"]
    assert [f["check"] for f in entry["detail"]["files"]] == ["purged", "purged"]
    assert body["payloads"]["missing"] == 2 and body["payloads"]["included"] == 0
    assert body["verdict"]["complete"] is False
    # The exports the purge keeps are still checked.
    exported = next(e for e in body["entries"] if e["name"] == "export.written")
    assert {f["check"] for f in exported["detail"]["files"]} == {"ok", "no_hash"}


# ------------------------------------------------------------------ regression


FIRM_READS = ("timeline", "timeline/steps", "audit", "spend", "calls")


async def test_the_firms_own_reads_answer_as_before(
    api: Api, ops: Api, seed: Seed, sessionmaker: Sessions, storage: LocalStorage
) -> None:
    sid, _ = await firm_study(api, seed, sessionmaker, storage)

    async def answers() -> dict[str, Any]:
        found = {}
        for name in FIRM_READS:
            response = await api.get("alice", f"/v1/studies/{sid}/{name}")
            assert response.status_code == 200, (name, response.text)
            found[name] = response.json()
        return found

    before = await answers()
    assert before["timeline/steps"]["steps"] and before["calls"]["items"]
    assert before["audit"]["items"] and before["spend"]["by_stage"]
    await opened(ops, sid, verify=True, payloads=True)
    after = await answers()
    for name in ("timeline/steps", "audit", "spend", "calls"):
        assert after[name] == before[name], name
    added = [e for e in after["timeline"]["items"] if e not in before["timeline"]["items"]]
    assert [e["event_type"] for e in added] == [ACCESS_EVENT]
    assert len(after["timeline"]["items"]) == len(before["timeline"]["items"]) + 1
