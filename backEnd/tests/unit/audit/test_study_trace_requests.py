"""What caused each row on a study's trace (EVAL_REPORT 166, docs/api/STUDY_TRACE.md section 10).

Rows written since the change carry the API request and its user (a run's start, its steps,
its calls, and a call the API made) or say that no request caused them (origin ``system``);
the trace then reports nothing missing and lists each request with what it reached. A row
written before the change (``TraceSeed(legacy=True)``) still reads as missing: the gap closes on
new rows only. Synthetic rows, no database.
"""

from __future__ import annotations

import uuid
from typing import Any

from tracetest_support import TraceSeed, clean_study, finding

from basis.api.schemas.study_trace import StudyTraceOut
from basis.audit.study_trace import GAPS, KNOWN_LIMITS, build_trace
from basis.db.enums import Stage

CAUSE_GAPS = (
    "action_without_request_id",
    "step_without_request_id",
    "call_without_request_id",
    "call_without_user",
    "run_origin_unknown",
    "event_without_actor",
)


def verified(seed: TraceSeed) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files())


def cause_gaps(document: dict[str, Any]) -> dict[str, int]:
    return {
        code: found["count"]
        for code in CAUSE_GAPS
        if (found := finding(document, "gaps", code)) is not None
    }


def legacy_study() -> TraceSeed:
    """The clean study's rows as written before the change: the API's own actions carry
    their request (they always did), the run, its steps and its call do not."""
    seed = TraceSeed(legacy=True)
    seed.action("study.created", 0)
    photo = seed.document(0.5)
    seed.action("study.started", 0.8)
    run = seed.run(1, ended=200)
    seed.stage(Stage.EXTRACTING, 2)
    seed.step(run, f"analyze_photo:{photo.id}:r1", 3, 10)
    seed.call(9, run=run, activity="analyze_photo", entity_id=photo.id)
    seed.stage(Stage.APPRAISAL_REVIEW, 20)
    seed.review(60)
    seed.stage(Stage.EXPORTING, 61)
    seed.step(run, "export_report:r1", 62, 4)
    seed.export(65)
    seed.stage(Stage.COMPLETED, 70)
    seed.signature(120)
    return seed


def test_new_rows_report_no_missing_cause_and_one_request_reaches_run_steps_and_calls() -> None:
    seed = clean_study()
    document = verified(seed)
    assert cause_gaps(document) == {}
    assert document["verdict"]["complete"] is True
    start = next(r for r in document["requests"] if r["request_id"] == "req-start")
    # study.started, run.started and run.ended; both steps; the call.
    assert (start["events"], start["steps"], start["calls"]) == (3, 2, 1)
    assert start["runs_started"] == [str(seed.runs[0].id)]
    assert start["user_ids"] == [str(seed.user.id)]
    assert start["cost_usd"] == "0.012500"
    call = next(e for e in document["entries"] if e["kind"] == "model_call")
    assert call["request_id"] == "req-start"
    assert call["actor"] == {"type": "engineer", "user_id": str(seed.user.id), "display": "Ada"}
    StudyTraceOut.model_validate(document)


def test_legacy_rows_still_read_as_missing() -> None:
    document = verified(legacy_study())
    assert cause_gaps(document) == {
        "step_without_request_id": 2,
        "call_without_request_id": 1,
        "run_origin_unknown": 1,
    }
    assert document["verdict"]["complete"] is False
    # The API's own actions had their request ids all along: they are listed, nothing else.
    assert all(r["steps"] == 0 and r["calls"] == 0 for r in document["requests"])
    call = next(e for e in document["entries"] if e["kind"] == "model_call")
    assert call["request_id"] is None and call["actor"]["type"] == "system"


def test_an_engineer_action_without_a_request_or_a_user_is_reported_on_any_row() -> None:
    seed = clean_study()
    seed.event("entity.corrected", 30, actor_type="engineer", actor_id=None, request_id=None)
    document = verified(seed)
    assert cause_gaps(document) == {"action_without_request_id": 1, "event_without_actor": 1}


def test_a_system_started_run_says_so_and_is_not_a_gap() -> None:
    seed = clean_study()
    system_run = seed.run(300, ended=400, request_id="ignored")
    # A run no request started: its start and its steps say origin system and carry no id.
    for event in seed.events:
        if event.run_id == system_run.run_id:
            event.request_id = None
            event.detail = {**(event.detail or {}), "origin": "system"}
            event.detail.pop("requested_by", None)
    seed.run_requests.pop(system_run.run_id)
    step = seed.step(system_run, "export_report:r2", 310, 3)
    step.detail = {"origin": "system"}
    seed.call(312, run=system_run, activity="export_report", request_id=None)
    document = verified(seed)
    assert cause_gaps(document) == {}
    # The same step without the explicit origin is a gap: silence is not "system".
    step.detail = None
    assert cause_gaps(verified(seed)) == {
        "step_without_request_id": 1,
        "call_without_request_id": 1,
    }


def test_a_call_the_api_made_nests_under_its_request_and_names_its_user() -> None:
    seed = clean_study()
    asset = uuid.uuid4()
    seed.action(
        "measurement.drafted", 150, request_id="req-draft", entity_type="asset", entity_id=asset
    )
    seed.call(149.5, run=None, activity="site_draft", request_id="req-draft")
    document = verified(seed)
    assert cause_gaps(document) == {}
    assert finding(document, "gaps", "call_unattached") is None
    drafted = next(e for e in document["entries"] if e["name"] == "measurement.drafted")
    call = next(
        e for e in document["entries"] if e["step"] and e["step"]["activity"] == "site_draft"
    )
    assert call["parent_seq"] == drafted["seq"] and call["depth"] == 1
    assert call["detail"]["attached_by"] == "request"
    request = next(r for r in document["requests"] if r["request_id"] == "req-draft")
    assert (request["events"], request["calls"]) == (1, 1)


def test_a_call_the_api_made_before_the_change_is_unattached_and_names_no_user() -> None:
    seed = clean_study()
    seed.call(149.5, run=None, activity="site_draft", user=False)
    document = verified(seed)
    assert cause_gaps(document) == {"call_without_request_id": 1, "call_without_user": 1}
    unattached = finding(document, "gaps", "call_unattached")
    assert (
        unattached is not None
        and "made outside a workflow step" in unattached["items"][0]["reason"]
    )


def test_a_call_whose_request_wrote_no_event_stays_unattached_and_says_so() -> None:
    seed = clean_study()
    seed.call(149.5, run=None, activity="site_draft", request_id="req-lonely")
    document = verified(seed)
    unattached = finding(document, "gaps", "call_unattached")
    assert unattached is not None
    assert "no event of its request req-lonely" in unattached["items"][0]["reason"]
    assert cause_gaps(document) == {}


def test_a_call_with_a_request_and_no_user_is_reported() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.call(15, run=run, activity="analyze_photo", user=False)
    assert cause_gaps(verified(seed)) == {"call_without_user": 1}


def test_an_event_and_a_call_carry_their_own_firm() -> None:
    """The entry shows the firm its row records, not the study's read again: the database
    keeps them equal (migration 0044), and the trace must show it if they ever are not."""
    seed = clean_study()
    own = uuid.uuid4()
    for row in (*seed.events, *seed.calls):
        row.org_id = own
    document = verified(seed)
    by_source: dict[str, set[str]] = {}
    for e in document["entries"]:
        by_source.setdefault(e["ids"]["source"], set()).add(e["org_id"])
    assert by_source.pop("study_events") == by_source.pop("llm_calls") == {str(own)}
    # Any entry from a row without a column of its own takes the study's firm.
    assert all(firms == {str(seed.org.id)} for firms in by_source.values())


def test_the_catalogue_and_the_limits_name_the_new_gaps() -> None:
    for code in CAUSE_GAPS:
        assert code in GAPS
    text = " ".join(KNOWN_LIMITS)
    assert "no org_id" not in text and "not carried" not in text
    assert "X-Request-Id" in text
