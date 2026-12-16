"""The developer-only rows of ``study_events`` stay out of everything a firm reads (EVAL_REPORT
167): every attempt's start and a gather's or capture's steps are for Basis developers' study
trace, never for a firm.

What is protected here, without a database (the rows themselves are read on PostgreSQL in
``tests/api/test_timeline_operator_only.py`` and ``tests/lifecycle/test_timeline_audit.py``):

* the set names exactly the types the workers write: the interceptor's start and the step
  recorder's start and end for both prefixes;
* both of the repository's reads by study and by user leave them out, whatever types are asked
  for (the SQL they compile to);
* no module reads ``study_events`` except the repository, the trace's repository and the
  readers listed here, each of which asks for named types only and none of the developer-only
  ones; and no other module names the model at all (an import under another name included),
  so a new reader fails this test until it is listed with how it treats them.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from sqlalchemy.dialects import postgresql

from basis.audit.study_trace import STEP_STARTED
from basis.db.repositories import audit, revision
from basis.db.repositories.study_event import OPERATOR_ONLY_EVENTS, StudyEventRepository
from basis.worker.work_steps import ENDED, STARTED

BASIS = Path(__file__).resolve().parents[3] / "basis"

# A query of the table: the model in a select or select_from, the trace's own reader, or SQL.
READS = re.compile(
    r"select\(\s*(?:func\.\w+\(\)\s*\)\s*\.select_from\()?StudyEvent\b"
    r"|select_from\(\s*StudyEvent\b"
    r"|_all\(\s*StudyEvent\b"
    r"|(?i:\b(?:from|join)\s+study_events\b)"
)

# Every module that queries the table, and why what it reads is right.
READERS = {
    # The repository itself: its reads leave the rows out (below).
    "db/repositories/study_event.py",
    # The developers' study trace: the one reader that must see them.
    "db/repositories/study_trace.py",
    # Named types only, none developer-only (checked below).
    "db/repositories/audit.py",
    "db/repositories/revision.py",
    # ``convention.promoted`` only.
    "activities/promote_conventions.py",
    # The ``geo.requested`` / ``capture.requested`` row's request id, for the worker's own
    # log lines and step rows.
    "worker/work_steps.py",
}


def test_the_set_is_what_the_workers_write() -> None:
    written = {STEP_STARTED} | {
        f"{prefix}.{kind}" for prefix in ("geo", "capture") for kind in (STARTED, ENDED)
    }
    assert written == OPERATOR_ONLY_EVENTS


def _sql(statement: object) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[attr-defined]


class _Capture:
    """A session that keeps the statement it is given and answers nothing."""

    def __init__(self) -> None:
        self.statements: list[object] = []

    async def scalars(self, statement: object) -> _Capture:
        self.statements.append(statement)
        return self

    async def execute(self, statement: object) -> _Capture:
        self.statements.append(statement)
        return self

    def all(self) -> list[object]:
        return []


async def test_both_reads_leave_the_rows_out_whatever_types_are_asked_for() -> None:
    session = _Capture()
    repo = StudyEventRepository(session)  # type: ignore[arg-type]
    await repo.list_for_study(uuid.uuid4())
    await repo.list_for_study(uuid.uuid4(), event_types=["activity.started"], limit=5)
    await repo.list_for_actor(uuid.uuid4())
    await repo.list_for_actor(uuid.uuid4(), event_types=["geo.step_ended"])
    assert len(session.statements) == 4
    for statement in session.statements:
        sql = _sql(statement)
        assert "study_events.event_type NOT IN" in sql, sql


def test_no_module_reads_the_table_except_the_listed_readers() -> None:
    found = {
        str(path.relative_to(BASIS))
        for path in BASIS.rglob("*.py")
        if "alembic" not in path.parts and READS.search(path.read_text(encoding="utf-8"))
    }
    assert found == READERS, (
        "a module reads study_events: say how it treats OPERATOR_ONLY_EVENTS and list it",
        found ^ READERS,
    )


# Every module that names the model, the readers above and those that only type with it.
NAMERS = READERS | {
    "db/models.py",  # where it is defined
    "audit/study_trace.py",  # builds the trace from the rows the trace's repository read
    "audit/timeline.py",  # steps and stages from rows a firm's read gave it
    "api/routes/report.py",  # types the export rows it reads through the repository
}
NAMES = re.compile(r"\bStudyEvent\b")


def test_no_other_module_names_the_model() -> None:
    """A query can be written under another name (``from basis.db.models import StudyEvent as
    E``): the name is in the import either way."""
    found = {
        str(path.relative_to(BASIS))
        for path in BASIS.rglob("*.py")
        if "alembic" not in path.parts and NAMES.search(path.read_text(encoding="utf-8"))
    }
    assert found == NAMERS, ("a module names StudyEvent: list it with what it does", found ^ NAMERS)


def test_the_listed_readers_ask_for_no_developer_only_type() -> None:
    named = {*audit.EVENT_KINDS, *audit._PRODUCING_EVENTS, *revision._HISTORY_EVENTS}
    assert named and not named & OPERATOR_ONLY_EVENTS
