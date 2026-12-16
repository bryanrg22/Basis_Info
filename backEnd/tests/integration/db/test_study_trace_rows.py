"""One study's trace read from PostgreSQL and from storage (``StudyTraceRepository``,
``trace_files.read_files``, the ``python -m basis.audit.study_trace`` command).

The breaks here are made in the real thing: a file deleted from storage or rewritten, a
``seq`` value lost to a rolled-back transaction, two transactions that commit out of order
(held open on purpose, never left to timing), a step claimed in ``activity_results`` and
never ended. The trace has to say each one. The command is read-only: a write through its
session is refused by PostgreSQL, and no table changes while it runs.
"""

from __future__ import annotations

import argparse
import io
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tracetest_support import TraceSeed, clean_study, finding, persist

from basis.api.schemas.study_trace import StudyTraceOut
from basis.audit import trace_console
from basis.audit.study_trace import build_trace
from basis.audit.trace_files import read_files, referenced_files
from basis.db.enums import Stage, StudyStatus
from basis.db.models import Base, Study, StudyEvent
from basis.db.repositories.activity_result import ActivityResultRepository
from basis.db.repositories.alert import STUDY_FAILED, AlertRepository
from basis.db.repositories.study_event import StudyEventRepository
from basis.db.repositories.study_trace import StudyTraceRepository, TraceRows, read_only
from basis.db.session import session_scope
from basis.storage import LocalStorage

pytestmark = pytest.mark.integration

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "objects")


async def load(committed: Sessions, seed: TraceSeed) -> TraceRows:
    rows = await trace_console.load(committed, seed.study.id)
    assert rows is not None
    return rows


async def verified(committed: Sessions, seed: TraceSeed, storage: LocalStorage) -> dict[str, Any]:
    rows = await load(committed, seed)
    return await trace_console.document_for(rows, storage, verify=True, payloads=False)


async def counts(committed: Sessions) -> dict[str, int]:
    """Rows in every table: what a read-only command must leave exactly as it was."""
    found = {}
    async with committed() as session:
        for table in Base.metadata.sorted_tables:
            found[table.name] = (
                await session.execute(select(func.count()).select_from(table))
            ).scalar_one()
    return found


def args(study_id: uuid.UUID, *extra: str) -> argparse.Namespace:
    return trace_console.build_parser().parse_args([str(study_id), *extra])


# ------------------------------------------------------------------ the loader


async def test_a_stored_study_reads_back_whole_complete_and_healthy(
    committed: Sessions, storage: LocalStorage
) -> None:
    seed = clean_study()
    seed.gather(130)
    seed.capture(200)
    await persist(committed, seed, storage=storage)
    rows = await load(committed, seed)
    assert rows.org.name == "Acme Engineering" and rows.users[seed.user.id].display_name == "Ada"
    assert len(rows.events) == len(seed.events) and len(rows.calls) == 1
    assert [e.seq for e in rows.events] == sorted(e.seq for e in rows.events)
    assert (len(rows.runs), len(rows.activity_results), len(rows.documents)) == (1, 2, 1)
    assert (len(rows.reviews), len(rows.signatures)) == (1, 1)
    assert (len(rows.gathers), len(rows.captures)) == (1, 1)
    assert rows.seq_holes.count == 0
    document = await trace_console.document_for(rows, storage, verify=True, payloads=False)
    StudyTraceOut.model_validate(document)
    # Nothing is open but what every gather and capture carries: their workers' steps.
    assert [g["code"] for g in document["gaps"]] == ["worker_steps_not_recorded"]
    assert document["problems"] == [] and document["verdict"]["files_checked"] is True
    # The same document as the one built from the rows in memory.
    in_memory = build_trace(seed.rows(), files=seed.files())
    assert [e["name"] for e in document["entries"]] == [e["name"] for e in in_memory["entries"]]
    assert document["totals"]["by_kind"] == in_memory["totals"]["by_kind"]
    assert document["totals"]["study"]["cost_usd"] == "0.012500"


async def test_a_clean_stored_study_is_complete_and_another_studys_rows_stay_out(
    committed: Sessions, storage: LocalStorage
) -> None:
    seed, other = clean_study(), clean_study("grace")
    other.gather(130, status="failed")
    await persist(committed, seed, storage=storage)
    await persist(committed, other, storage=storage)
    document = await verified(committed, seed, storage)
    assert document["verdict"]["complete"] is True and document["verdict"]["healthy"] is True
    assert {e["study_id"] for e in document["entries"]} == {str(seed.study.id)}
    assert len(document["entries"]) == len(seed.events) + len(seed.calls)
    # The other study's events took seq values after this one's: not holes of this study.
    assert finding(document, "gaps", "event_seq_hole") is None
    assert (await verified(committed, other, storage))["verdict"]["healthy"] is False


async def test_an_unknown_study_is_none(committed: Sessions) -> None:
    assert await trace_console.load(committed, uuid.uuid4()) is None


async def test_rows_written_after_a_read_arrive_with_a_refresh(committed: Sessions) -> None:
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    await persist(committed, seed)
    rows = await load(committed, seed)
    assert (len(rows.events), len(rows.calls), len(rows.activity_results)) == (2, 0, 0)
    later = TraceSeed(study_id=seed.study.id, org_id=seed.org.id, user_id=seed.user.id)
    later.runs.append(run)
    later.step(run, "list_photos", 3, 1)
    later.call(3.5, run=run, activity="list_photos", elapsed_ms=100)
    later.runs.clear()
    await persist(committed, later)
    async with session_scope(committed) as session:
        study = await session.get(Study, seed.study.id)
        assert study is not None
        study.status = StudyStatus.WAITING_REVIEW
    fresh = await trace_console.refresh(committed, rows)
    assert (len(fresh.events), len(fresh.calls), len(fresh.activity_results)) == (3, 1, 1)
    assert fresh.study.status is StudyStatus.WAITING_REVIEW
    assert [e.seq for e in fresh.events] == sorted({e.seq for e in fresh.events})
    again = await trace_console.refresh(committed, fresh)
    assert (len(again.events), len(again.calls)) == (3, 1)  # nothing twice


# ------------------------------------------------------------------ broken for real


async def test_a_seq_lost_to_a_rolled_back_transaction_is_a_hole_the_trace_names(
    committed: Sessions,
) -> None:
    seed = TraceSeed(status=StudyStatus.DRAFT)
    seed.action("study.created", 0)
    await persist(committed, seed)
    # A transaction takes the next seq and rolls back: the value is gone for good.
    async with committed() as session:
        await StudyEventRepository(session).record(seed.study.id, "lost.forever", actor="system")
        await session.flush()
        await session.rollback()
    async with session_scope(committed) as session:
        await StudyEventRepository(session).record(seed.study.id, "study.started", actor="system")
    rows = await load(committed, seed)
    first, second = rows.events
    assert second.seq == first.seq + 2 and rows.seq_holes.values == (first.seq + 1,)
    document = build_trace(rows)
    gap = finding(document, "gaps", "event_seq_hole")
    assert gap is not None and gap["open"] == 1
    assert gap["items"][0]["name"] == "study.created"
    assert gap["items"][0]["reason"] == (
        f"after event seq {first.seq}: seq {first.seq + 1} (1) belong to no row of any study"
    )
    assert document["verdict"]["complete"] is False


async def test_a_transaction_that_began_first_and_wrote_second_is_no_gap(
    committed: Sessions,
) -> None:
    """Two healthy writers: the slow one begins first (its rows carry its start time) and
    inserts second (its row gets the higher seq). Seq and time disagree with no fault, and
    the rows commit in seq order: nothing a reader could miss (EVAL_REPORT 167; section 164
    reported this as ``event_out_of_order``)."""
    seed = TraceSeed(status=StudyStatus.DRAFT)
    seed.action("study.created", 0)
    await persist(committed, seed)
    async with committed() as slow:
        await slow.execute(text("SELECT now()"))
        async with session_scope(committed) as fast:
            await fast.execute(text("SELECT pg_sleep(0.02)"))
            await StudyEventRepository(fast).record(seed.study.id, "fast.one", actor="system")
        await StudyEventRepository(slow).record(seed.study.id, "slow.one", actor="system")
        await slow.commit()
    rows = await load(committed, seed)
    by_type = {e.event_type: e for e in rows.events}
    assert by_type["slow.one"].seq > by_type["fast.one"].seq
    assert by_type["slow.one"].created_at < by_type["fast.one"].created_at
    assert finding(build_trace(rows), "gaps", "event_out_of_order") is None


async def test_follow_reads_a_row_that_commits_below_what_it_has_read(committed: Sessions) -> None:
    """The fault a reader by ``seq`` has: the slow transaction inserts first (the lower seq)
    and commits after the fast one's row (the higher seq) was read. Paging on from the last
    seq never returns it; ``--follow`` reads it on its next poll, prints it once and says so
    (EVAL_REPORT 167). Two real transactions."""
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    seed.action("study.created", 0)
    await persist(committed, seed)
    async with committed() as slow:
        await StudyEventRepository(slow).record(seed.study.id, "slow.one", actor="system")
        async with session_scope(committed) as fast:
            await StudyEventRepository(fast).record(seed.study.id, "fast.one", actor="system")
        polls: list[float] = []

        async def slow_commits(seconds: float) -> None:
            polls.append(seconds)
            if len(polls) == 1:
                await slow.commit()
                async with session_scope(committed) as session:
                    study = await session.get(Study, seed.study.id)
                    assert study is not None
                    study.status = StudyStatus.WAITING_REVIEW

        out = io.StringIO()
        await trace_console.run(
            args(seed.study.id, "--follow", "--interval", "0.1"),
            committed,
            None,
            out=out,
            sleep=slow_commits,
        )
    rows = await load(committed, seed)
    by_type = {e.event_type: e for e in rows.events}
    slow_seq, fast_seq = by_type["slow.one"].seq, by_type["fast.one"].seq
    assert slow_seq < fast_seq
    # What a reader paging by seq gets after it read the fast row: not the slow one.
    async with read_only(committed) as session:
        after = await StudyEventRepository(session).list_for_study(
            seed.study.id, after_seq=fast_seq
        )
    assert after.items == []
    lines = out.getvalue().splitlines()
    # An entry line starts with its time; the findings below name rows by seq, not by type.
    assert sum("slow.one" in line and line.startswith("20") for line in lines) == 1, lines
    assert sum("fast.one" in line and line.startswith("20") for line in lines) == 1
    printed = out.getvalue()
    assert "event_out_of_order: 1 (0 open)" in printed, printed
    assert f"event seq {slow_seq} became visible after seq {fast_seq} had been read" in printed


async def test_a_step_claimed_and_never_ended_is_open_in_the_trace(committed: Sessions) -> None:
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    await persist(committed, seed)
    # What run_once does first, in its own transaction; then the worker dies.
    async with session_scope(committed) as session:
        await ActivityResultRepository(session).claim(
            run.id, "extract_appraisal", f"{run.workflow_id}:{run.run_id}:extract_appraisal:r1"
        )
    document = build_trace(await load(committed, seed))
    gap = finding(document, "gaps", "step_open")
    assert gap is not None and gap["open"] == 1
    entry = document["entries"][gap["items"][0]["entry"] - 1]
    assert (entry["name"], entry["status"]) == ("extract_appraisal:r1", "open")
    assert entry["run"]["run_id"] == run.run_id
    assert document["verdict"]["complete"] is False


async def test_an_alert_raised_for_the_study_is_in_its_trace(committed: Sessions) -> None:
    seed = clean_study()
    await persist(committed, seed)
    async with session_scope(committed) as session:
        raised = await AlertRepository(session).raise_once(
            key=f"study_failed:{seed.study.id}",
            kind=STUDY_FAILED,
            payload={"code": "BASIS-WF-001"},
            study_id=seed.study.id,
        )
    assert raised is not None
    rows = await load(committed, seed)
    assert [a.id for a in rows.alerts] == [raised.id]
    document = build_trace(rows)
    problem = finding(document, "problems", "alert")
    assert problem is not None and problem["items"][0]["name"] == "alert.study_failed"


@pytest.mark.parametrize("which", ["request", "response"])
async def test_a_stored_prompt_or_answer_deleted_or_rewritten_is_reported(
    committed: Sessions, storage: LocalStorage, which: str
) -> None:
    seed = clean_study()
    await persist(committed, seed, storage=storage)
    assert (await verified(committed, seed, storage))["verdict"]["complete"] is True
    call = seed.calls[0]
    uri = call.request_uri if which == "request" else call.response_uri
    recorded = call.request_sha256 if which == "request" else call.response_sha256
    assert uri and recorded
    path = storage.path_for(uri)
    original = path.read_bytes()
    # One byte changed: the same length, another sha256.
    path.write_bytes(original[:-1] + (b"]" if original[-1:] != b"]" else b"}"))
    document = await verified(committed, seed, storage)
    gap = finding(document, "gaps", "file_hash_mismatch")
    assert gap is not None and document["verdict"]["complete"] is False
    assert gap["items"][0]["name"] == "chat gpt-test" and recorded in gap["items"][0]["reason"]
    assert gap["items"][0]["reason"].startswith(f"{which} {uri}: recorded sha256 ")
    path.unlink()
    document = await verified(committed, seed, storage)
    gap = finding(document, "gaps", "file_missing")
    assert gap is not None and finding(document, "gaps", "file_hash_mismatch") is None
    assert gap["items"][0]["reason"] == f"{which} {uri} is not in storage"
    entry = document["entries"][gap["items"][0]["entry"] - 1]
    assert entry["ids"]["call_id"] == str(call.id)
    assert document["verdict"]["complete"] is False and document["verdict"]["files_checked"] is True


async def test_an_export_deleted_or_rewritten_in_storage_is_reported(
    committed: Sessions, storage: LocalStorage
) -> None:
    seed = clean_study()
    await persist(committed, seed, storage=storage)
    [export] = [e for e in seed.events if e.event_type == "export.written"]
    path = storage.path_for(export.detail["uri"])
    path.write_bytes(b'{"format": 1, "assets": "edited after export.written"}')
    document = await verified(committed, seed, storage)
    gap = finding(document, "gaps", "file_hash_mismatch")
    assert gap is not None and gap["items"][0]["name"] == "export.written"
    assert export.detail["sha256"] in gap["items"][0]["reason"]
    path.unlink()
    storage.path_for(seed.signatures[0].pdf_uri).unlink()
    document = await verified(committed, seed, storage)
    gap = finding(document, "gaps", "file_missing")
    assert gap is not None
    assert [i["name"] for i in gap["items"]] == ["export.written", "report.signed"]
    assert document["verdict"]["complete"] is False


async def test_files_are_hashed_whole_and_kept_only_up_to_the_caps(
    committed: Sessions, storage: LocalStorage
) -> None:
    seed = clean_study()
    run = seed.runs[0]
    big = json.dumps({"messages": ["x" * 5000]}).encode()
    for index in range(3):
        seed.call(9 + index / 10, run=run, activity="analyze_photo", payloads=(big, b'{"o": 1}'))
    await persist(committed, seed, storage=storage)
    rows = await load(committed, seed)
    refs = referenced_files(rows)
    files = await read_files(
        storage,
        refs,
        keep=lambda ref: ref.role == "request",
        max_payload_bytes=1000,
        max_total_payload_bytes=2500,
    )
    assert len(files) == len(refs) and all(read.present for read in files.values())
    kept = [read for read in files.values() if read.kept]
    assert sorted(len(read.content or b"") for read in kept) == [62, 438, 1000, 1000]
    assert sum(len(read.content or b"") for read in kept) == 2500
    for ref in refs:
        if ref.sha256 is not None:
            assert files[ref.uri].sha256 == ref.sha256  # the whole file, whatever was kept
    document = await trace_console.document_for(
        rows,
        storage,
        verify=True,
        payloads=True,
        max_payload_bytes=1000,
        max_total_payload_bytes=2500,
    )
    assert document["verdict"]["complete"] is True
    payloads = document["payloads"]
    assert payloads["bytes"] <= 2500 and payloads["truncated"] >= 3 and payloads["omitted"] >= 1
    assert payloads["included"] + payloads["omitted"] == 8


# ------------------------------------------------------------------ the command


async def test_the_command_prints_the_trace_and_changes_nothing(
    committed: Sessions, storage: LocalStorage, tmp_path: Path
) -> None:
    seed = clean_study()
    await persist(committed, seed, storage=storage)
    before = await counts(committed)
    out = io.StringIO()
    target = tmp_path / "trace.json"
    status = await trace_console.run(
        args(seed.study.id, "--verify", "--payloads", "--out", str(target)),
        committed,
        storage,
        out=out,
    )
    printed = out.getvalue()
    assert status == trace_console.EXIT_OK
    assert await counts(committed) == before  # not one row written anywhere
    assert "Harbor House" in printed and "Acme Engineering" in printed
    assert "VERDICT  COMPLETE: no open gap. HEALTHY: no open problem." in printed
    assert printed.rstrip().endswith(f"wrote {target}")
    written = json.loads(target.read_text(encoding="utf-8"))
    StudyTraceOut.model_validate(written)
    assert written["verdict"]["complete"] is True and written["payloads"]["included"] == 2
    [call] = [e for e in written["entries"] if e["kind"] == "model_call"]
    assert call["detail"]["files"][0]["payload"]["content"] == {
        "messages": [{"role": "user", "content": "count the doors"}]
    }
    # Without the files opened the same study is not complete, and the command says so.
    out = io.StringIO()
    status = await trace_console.run(args(seed.study.id, "--quiet"), committed, None, out=out)
    assert status == trace_console.EXIT_FINDINGS
    assert "Stored files were NOT opened" in out.getvalue()
    assert "files_not_checked" in out.getvalue()
    assert await counts(committed) == before


async def test_the_command_ends_with_the_gaps_when_something_is_broken(
    committed: Sessions, storage: LocalStorage
) -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.result(run, "measure_rooms:r1", 63)
    await persist(committed, seed, storage=storage)
    storage.path_for(seed.calls[0].response_uri or "").unlink()
    out = io.StringIO()
    status = await trace_console.run(args(seed.study.id, "--verify"), committed, storage, out=out)
    printed = out.getvalue()
    assert status == trace_console.EXIT_FINDINGS
    tail = printed[printed.index("GAPS (") :]
    assert "step_open: 1 (1 open)" in tail and "file_missing: 1 (1 open)" in tail
    assert "measure_rooms:r1 was started at" in tail and "is not in storage" in tail
    assert tail.index("NOT CHECKED") < tail.index("VERDICT  NOT COMPLETE: 2 open gaps.")
    assert printed.rstrip().splitlines()[-1].startswith("VERDICT  NOT COMPLETE")
    # The open step is on the page as a line of its own.
    assert any("measure_rooms:r1" in line and "open" in line for line in printed.splitlines())


async def test_the_command_says_so_for_a_study_that_does_not_exist(
    committed: Sessions, capsys: pytest.CaptureFixture[str]
) -> None:
    unknown = uuid.uuid4()
    out = io.StringIO()
    status = await trace_console.run(args(unknown), committed, None, out=out)
    assert status == trace_console.EXIT_NO_STUDY and out.getvalue() == ""
    assert capsys.readouterr().err == f"no study {unknown}\n"


async def test_the_commands_session_cannot_write(committed: Sessions) -> None:
    seed = clean_study()
    await persist(committed, seed)
    with pytest.raises(DBAPIError, match="read-only transaction"):
        async with read_only(committed) as session:
            assert await StudyTraceRepository(session).load(seed.study.id) is not None
            session.add(
                StudyEvent(study_id=seed.study.id, event_type="written.anyway", actor_type="system")
            )
            await session.flush()
    rows = await load(committed, seed)
    assert "written.anyway" not in {e.event_type for e in rows.events}


async def test_follow_prints_each_new_entry_once_and_ends_at_a_gate(committed: Sessions) -> None:
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    seed.action("study.created", 0)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    await persist(committed, seed)
    waits: list[float] = []

    async def worker_moves_on(seconds: float) -> None:
        """Stands in for the wait between reads: the study moves while the command sleeps."""
        waits.append(seconds)
        later = TraceSeed(study_id=seed.study.id, org_id=seed.org.id, user_id=seed.user.id)
        if len(waits) == 1:
            later.result(run, "extract_appraisal:r1", 3)
            later.activity_results[0].run_id = run.id
        elif len(waits) == 2:
            later.step(run, "extract_appraisal:r1", 3, 5, result=False)
            later.call(6, run=run, activity="extract_appraisal", elapsed_ms=900)
            later.stage(Stage.APPRAISAL_REVIEW, 9)
        await persist(committed, later)
        if len(waits) == 2:
            async with session_scope(committed) as session:
                await ActivityResultRepository(session).complete(
                    f"{run.workflow_id}:{run.run_id}:extract_appraisal:r1", "{}"
                )
                study = await session.get(Study, seed.study.id)
                assert study is not None
                study.status = StudyStatus.WAITING_REVIEW

    before = await counts(committed)
    out = io.StringIO()
    status = await trace_console.run(
        args(seed.study.id, "--follow", "--interval", "0.25"),
        committed,
        None,
        out=out,
        sleep=worker_moves_on,
    )
    printed = out.getvalue()
    # Read 1: three entries. Read 2: the open step. Read 3: its end, the call, the gate.
    # Read 4: nothing new and the study waits for an engineer: the command ends.
    assert waits == [0.25, 0.25, 0.25]
    lines = printed.splitlines()
    for name in ("study.created", "run.started", "stage.entered extracting", "chat gpt-test"):
        assert sum(name in line for line in lines) == 1, name
    # The entry lines (a finding naming the step is not one; EVAL_REPORT 166 added
    # step_without_request_id, which the later rows, written with no origin, raise).
    step_lines = [line for line in lines if "  step " in line and "extract_appraisal:r1" in line]
    assert len(step_lines) == 2 and "open" in step_lines[0] and "ok" in step_lines[1]
    assert "stage.entered appraisal_review" in printed
    assert printed.rstrip().splitlines()[-1].startswith("VERDICT  NOT COMPLETE")
    assert "run_open" in printed  # the run has not ended: said, not hidden
    assert status == trace_console.EXIT_FINDINGS
    after = await counts(committed)
    assert after["study_events"] == before["study_events"] + 2  # the worker's, not the command's


async def test_follow_reads_a_call_that_commits_below_what_it_has_read(committed: Sessions) -> None:
    """The same for the ledger, which ``--follow`` pages by recorded time: a call recorded
    earlier commits after a later one was read; it is read on the next poll."""
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    seed.action("study.created", 0)
    await persist(committed, seed)
    later = TraceSeed(study_id=seed.study.id, org_id=seed.org.id, user_id=seed.user.id)
    early_call = later.call(5, run=None, activity="extract_appraisal")
    late_read = later.call(10, run=None, activity="extract_appraisal")
    async with committed() as slow:
        slow.add(early_call)
        await slow.flush()
        async with session_scope(committed) as fast:
            fast.add(late_read)
        polls: list[float] = []

        async def slow_commits(seconds: float) -> None:
            polls.append(seconds)
            if len(polls) == 1:
                await slow.commit()
                async with session_scope(committed) as session:
                    study = await session.get(Study, seed.study.id)
                    assert study is not None
                    study.status = StudyStatus.WAITING_REVIEW

        out = io.StringIO()
        await trace_console.run(
            args(seed.study.id, "--follow", "--interval", "0.1"),
            committed,
            None,
            out=out,
            sleep=slow_commits,
        )
    printed = out.getvalue()
    calls = [line for line in printed.splitlines() if line.startswith("20") and "gpt-test" in line]
    assert len(calls) == 2, printed
    assert "event_out_of_order: 1 (0 open)" in printed, printed
    [line] = [line for line in printed.splitlines() if "became visible" in line]
    assert f"resolved  call {str(early_call.id)[:8]} became visible" in line, line


async def test_follow_on_a_study_that_already_ended_prints_it_once_and_stops(
    committed: Sessions,
) -> None:
    seed = clean_study()
    await persist(committed, seed)

    async def never(seconds: float) -> None:
        raise AssertionError("a settled study is not polled")

    out = io.StringIO()
    await trace_console.run(args(seed.study.id, "--follow"), committed, None, out=out, sleep=never)
    assert sum("report.signed" in line for line in out.getvalue().splitlines()) == 1
