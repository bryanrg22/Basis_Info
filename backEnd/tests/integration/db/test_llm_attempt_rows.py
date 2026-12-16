"""Every attempt of a model call in PostgreSQL, and what each reader of ``llm_calls`` sees
(EVAL_REPORT 168).

The real providers over a mock HTTP transport (``llmtest_support``), the production recorder
(``LlmCallRecorder``) and the real ledger: a scripted study makes four calls, one rate
limited once and then answered, one that times out, one clean and one refused by the model.
The same calls are made with ``LLM_LEDGER_ATTEMPTS`` on and off. What is protected:

* with attempts on, every HTTP request sent is a row, and the trace shows each one;
* what a firm reads (``GET .../spend``, ``.../calls``, the export's rows) is identical on and
  off, row for row and cent for cent: the developer-only rows never reach it;
* the budget's sum over every row equals the firm's total (the developer rows cost 0, which
  the database itself enforces).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from dbtest_support import Factory
from llmtest_support import ANSWER_COST, Host, completion, pool, request
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from basis.audit import trace_console
from basis.db.models import LlmCall
from basis.db.repositories.llm_call import LlmCallRepository
from basis.db.session import session_scope
from basis.llm import Budget
from basis.llm.call import CallContext, call_model
from basis.llm.recorder import LlmCallRecorder

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]

# (primary host answers, secondary host answers) of each scripted call.
STUDY_CALLS: tuple[tuple[tuple[Any, ...], tuple[Any, ...]], ...] = (
    ((429, completion()), (completion(),)),  # rate limited, retried, answered
    ((httpx2.ReadTimeout("slow"),), (completion(),)),  # timed out: no usage
    ((completion(),), (completion(),)),  # clean
    ((completion(content="", refusal="no"),), (completion(),)),  # refused: usage reported
)


async def scripted_study(committed: Sessions, *, attempts: bool) -> tuple[uuid.UUID, int]:
    """The study's id and the HTTP requests its calls sent."""
    async with session_scope(committed) as session:
        study = await Factory(session).study()
    recorder = LlmCallRecorder(committed, build_sha="test", attempts=attempts)
    sent = 0
    for primary, secondary in STUDY_CALLS:
        a, b = Host(*primary), Host(*secondary)
        ctx = CallContext(
            study_id=study.id,
            run_id=None,
            activity="analyze_photo",
            budget=Budget(remaining_usd=10.0),
            recorder=recorder,
            stage="extracting",
        )
        try:
            await call_model(pool(a, b), request(), ctx)
        except Exception:  # noqa: BLE001, S110 - the rows are what is measured
            pass
        sent += a.sent + b.sent
    return study.id, sent


async def firm_view(committed: Sessions, study_id: uuid.UUID) -> dict[str, Any]:
    """What the firm-facing reads return, without the row ids (which differ run to run)."""
    async with session_scope(committed) as session:
        repo = LlmCallRepository(session)
        spend = await repo.spend(study_id)
        page = await repo.page(study_id, limit=200)
        export = await repo.list_for_study(study_id)
        budget = await repo.spent_usd(study_id)
    shape = [(r.status, r.provider, r.input_tokens, r.cost_usd, r.error_kind) for r in page.items]
    return {
        "total": (spend.total.calls, spend.total.errors, spend.total.cost_usd),
        "by_kind": [(g.key, g.calls, g.errors, g.cost_usd) for g in spend.by_kind],
        "by_activity": [(g.key, g.calls, g.cost_usd) for g in spend.by_activity],
        "page": [s[:4] for s in shape],
        "export": [(r.status, r.provider, r.input_tokens, r.cost_usd) for r in export],
        "budget": budget,
    }


async def every_row(committed: Sessions, study_id: uuid.UUID) -> list[LlmCall]:
    async with session_scope(committed) as session:
        stmt = select(LlmCall).where(LlmCall.study_id == study_id)
        return list((await session.scalars(stmt.order_by(LlmCall.created_at))).all())


async def test_every_request_is_a_row_and_the_firm_sees_what_it_saw_before(
    committed: Sessions,
) -> None:
    before, sent_before = await scripted_study(committed, attempts=False)
    after, sent_after = await scripted_study(committed, attempts=True)
    assert sent_before == sent_after == 5

    old_rows, new_rows = await every_row(committed, before), await every_row(committed, after)
    # Before: 3 rows for 5 requests (the 429 and the timeout wrote nothing). After: 5.
    assert (len(old_rows), len(new_rows)) == (3, 5)
    assert sum(1 for r in new_rows if r.developer_only) == 2
    assert {r.error_kind for r in new_rows if r.developer_only} == {"rate_limited", "timeout"}
    assert all(r.logical_call_id is None for r in old_rows)
    assert len({r.logical_call_id for r in new_rows}) == 4  # four calls

    old_view, new_view = await firm_view(committed, before), await firm_view(committed, after)
    assert new_view == old_view  # every firm-facing read, unchanged
    assert old_view["total"] == (3, 1, 3 * ANSWER_COST)
    # The budget sums every row; the developer rows cost 0, so it is the firm's total.
    assert new_view["budget"] == new_view["total"][2] == 3 * ANSWER_COST
    assert sum((r.cost_usd for r in new_rows), Decimal(0)) == 3 * ANSWER_COST


async def test_the_trace_shows_every_attempt_and_says_the_old_calls_are_not_complete(
    committed: Sessions,
) -> None:
    before, _ = await scripted_study(committed, attempts=False)
    after, _ = await scripted_study(committed, attempts=True)
    documents = {}
    for name, study_id in (("before", before), ("after", after)):
        rows = await trace_console.load(committed, study_id)
        assert rows is not None
        documents[name] = await trace_console.document_for(rows, None, verify=False, payloads=False)
    old, new = documents["before"], documents["after"]
    assert old["totals"]["study"]["model_calls"] == 3 and new["totals"]["study"]["model_calls"] == 5
    assert new["totals"]["study"]["cost_usd"] == old["totals"]["study"]["cost_usd"]
    assert new["totals"]["study"]["retried_attempts"] == 1
    assert new["totals"]["study"]["developer_only_calls"] == 2
    old_gaps = {f["code"]: f for f in old["gaps"]}
    new_gaps = {f["code"]: f for f in new["gaps"]}
    # Before: each call is a gap (its failed attempts may be missing). After: none is.
    assert old_gaps["call_attempts_not_recorded"]["count"] == 3
    for code in (
        "call_attempts_not_recorded",
        "call_attempt_missing",
        "call_final_missing",
        "call_attempts_inconsistent",
    ):
        assert code not in new_gaps, code
    statuses = [
        (e["detail"]["call_attempt"], e["detail"]["error_kind"], e["detail"]["http_status"])
        for e in new["entries"]
        if e["kind"] == "model_call"
    ]
    assert sorted(statuses, key=str) == sorted(
        [(1, "rate_limited", 429), (2, None, None), (1, "timeout", None), (1, None, None),
         (1, "refusal", None)],
        key=str,
    )  # fmt: skip


async def test_the_database_refuses_a_developer_row_that_costs_anything(
    committed: Sessions,
) -> None:
    after, _ = await scripted_study(committed, attempts=True)
    with pytest.raises(IntegrityError, match="developer_only_costs_nothing"):
        async with session_scope(committed) as session:
            await session.execute(
                update(LlmCall)
                .where(LlmCall.study_id == after, LlmCall.developer_only.is_(True))
                .values(cost_usd=Decimal("0.01"))
            )
    async with session_scope(committed) as session:
        count = await session.scalar(
            select(func.count()).select_from(LlmCall).where(LlmCall.developer_only.is_(True))
        )
    assert count == 2
