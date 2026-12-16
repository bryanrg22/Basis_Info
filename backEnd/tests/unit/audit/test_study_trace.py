"""One study's whole trace (``basis.audit.study_trace.build_trace``) on synthetic rows.

The shape: one envelope for every entry, every row once and never twice, one order, calls
nested under the step attempt they provably belong to, totals that add up, payload caps, and
a verdict that is ``complete`` only when nothing is open. What the trace says when something
is broken is ``test_study_trace_broken.py``.
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from tracetest_support import TraceSeed, clean_study, entry_named, finding, sha, stored

from basis.api.schemas.study_trace import StudyTraceOut, TraceKind
from basis.audit import study_trace
from basis.audit.study_trace import build_trace, page
from basis.audit.trace_files import FileRead, referenced_files
from basis.db.enums import Stage, StudyStatus
from basis.db.repositories import study_event as study_event_repository

DOC = Path(__file__).resolve().parents[4] / "docs" / "api" / "STUDY_TRACE.md"


def verified(seed: TraceSeed, **options: Any) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files(), **options)


def test_a_clean_study_is_complete_and_healthy_only_with_its_files_opened() -> None:
    seed = clean_study()
    document = verified(seed)
    assert document["schema_version"] == 1
    assert document["verdict"] == {
        "complete": True,
        "healthy": True,
        "open_gaps": 0,
        "open_problems": 0,
        "files_checked": True,
        "summary": "COMPLETE: no open gap. HEALTHY: no open problem.",
    }
    assert document["gaps"] == [] and document["problems"] == []
    # The same rows without the stored files opened: never complete.
    unopened = build_trace(seed.rows())
    assert unopened["verdict"]["complete"] is False
    assert unopened["verdict"]["files_checked"] is False
    gap = finding(unopened, "gaps", "files_not_checked")
    assert gap is not None and gap["open"] == 1
    assert "7 of the 7 stored files" in gap["items"][0]["reason"]
    # What a trace with no gap still does not prove is always in the document.
    assert len(document["not_checked"]) >= 6 and document["known_limits"]


def test_every_entry_has_the_one_envelope_and_the_document_is_the_routes_contract() -> None:
    seed = clean_study()
    seed.gather(130)
    seed.capture(200)
    document = verified(seed)
    for entry in document["entries"]:
        assert tuple(entry) == study_trace.ENVELOPE
        assert entry["org_id"] == str(seed.org.id) and entry["study_id"] == str(seed.study.id)
        assert entry["kind"] in study_trace.KINDS
        assert entry["status"] in (None, *study_trace.STATUSES)
        assert entry["ids"]["source"] and entry["ids"]["id"]
    assert [e["seq"] for e in document["entries"]] == list(range(1, len(document["entries"]) + 1))
    StudyTraceOut.model_validate(document)
    json.dumps(document)  # plain JSON: no datetime, Decimal or UUID left in it
    # The schema's kinds are the builder's kinds.
    assert set(TraceKind.__args__) == set(study_trace.KINDS)  # type: ignore[attr-defined]


def test_the_study_block_names_the_firm_the_creator_and_each_run() -> None:
    seed = clean_study()
    study = verified(seed)["study"]
    assert study["id"] == str(seed.study.id) and study["name"] == "Harbor House"
    assert (study["status"], study["stage"], study["revision"]) == ("completed", "completed", 1)
    assert study["org"] == {"id": str(seed.org.id), "name": "Acme Engineering"}
    assert study["created_by"] == {"user_id": str(seed.user.id), "display": "Ada"}
    assert study["workflow_id"] == "study-wf"
    [run] = study["runs"]
    assert run["id"] == str(seed.runs[0].id) and run["run_id"] == "temporal-1"
    assert (run["outcome"], run["workflow_version"]) == ("completed", "v1")
    assert run["started_at"] and run["ended_at"]


def test_a_person_is_named_by_display_name_then_email_and_a_missing_user_by_id() -> None:
    seed = clean_study()
    seed.user.display_name = None
    stranger = uuid.uuid4()
    seed.action("study.archived", 300, actor_id=stranger)
    document = verified(seed)
    assert entry_named(document, "study.created")["actor"] == {
        "type": "engineer",
        "user_id": str(seed.user.id),
        "display": "ada@example.test",
    }
    assert entry_named(document, "study.archived")["actor"] == {
        "type": "engineer",
        "user_id": str(stranger),
        "display": None,
    }


def test_a_study_with_no_events_has_no_entries_and_says_nothing_is_wrong() -> None:
    seed = TraceSeed(status=StudyStatus.DRAFT)
    document = build_trace(seed.rows())
    assert document["entries"] == []
    assert document["totals"]["study"]["entries"] == 0
    assert document["totals"]["study"]["first_at"] is None
    assert document["totals"]["study"]["cost_usd"] == "0.000000"
    assert document["verdict"]["complete"] is True and document["verdict"]["healthy"] is True
    assert document["study"]["runs"] == []
    StudyTraceOut.model_validate(document)


# ------------------------------------------------------------------ every row once


def test_every_event_is_exactly_one_entry_whatever_its_type() -> None:
    seed = clean_study()
    seed.action("something.new", 301)  # a type the builder has never heard of
    seed.event("something.else", 302, actor_type="model")
    seed.event("operator.trace_accessed", 303, actor_type="operator", actor_id=seed.user.id)
    document = verified(seed)
    from_events = [e for e in document["entries"] if e["ids"]["source"] == "study_events"]
    assert sorted(e["ids"]["event_seq"] for e in from_events) == sorted(e.seq for e in seed.events)
    assert entry_named(document, "something.new")["kind"] == "user_action"
    assert entry_named(document, "something.else")["kind"] == "model_change"
    assert entry_named(document, "operator.trace_accessed")["kind"] == "operator_action"
    assert document["totals"]["study"]["events"] == len(seed.events)
    assert sum(document["totals"]["by_event"].values()) == len(seed.events)


def test_an_event_that_stands_for_a_row_carries_it_and_no_second_entry_is_made() -> None:
    seed = clean_study()
    seed.review(250, corrections=2)
    document = verified(seed)
    upload = entry_named(document, "document.uploaded")
    photo = seed.documents[0]
    assert upload["kind"] == "input"
    assert upload["ids"]["document_id"] == str(photo.id)
    assert upload["detail"]["document"]["sha256"] == photo.sha256
    assert upload["detail"]["document"]["bytes"] == photo.bytes
    assert upload["detail"]["document"]["uri"] == photo.gcs_uri
    assert upload["detail"]["files"] == [
        {"role": "upload", "uri": photo.gcs_uri, "sha256": photo.sha256, "check": "ok", "bytes": 4}
    ]
    signed = entry_named(document, "report.signed")
    assert signed["kind"] == "signature"
    assert signed["ids"]["signature_id"] == str(seed.signatures[0].id)
    assert signed["detail"]["signature"]["pdf_sha256"] == seed.signatures[0].pdf_sha256
    decided = [e for e in document["entries"] if e["name"] == "review.decided"]
    assert {e["ids"]["review_id"] for e in decided} == {str(r.id) for r in seed.reviews}
    corrected = [e for e in document["entries"] if e["name"] == "correction.recorded"]
    assert {e["ids"]["correction_id"] for e in corrected} == {str(c.id) for c in seed.corrections}
    assert corrected[0]["detail"]["before"] == {"name": "Kitchn"}
    assert corrected[0]["detail"]["after"] == {"name": "Kitchen"}
    # No row got an entry of its own beside its event.
    assert not [e for e in document["entries"] if e["name"].endswith(".row")]
    assert finding(document, "gaps", "row_without_event") is None


def test_a_row_no_event_stands_for_gets_its_own_entry_and_is_a_gap() -> None:
    seed = clean_study()
    orphan_photo = seed.document(5, event=False)
    seed.document(6, confirmed=False)  # registered, never confirmed: no event is expected
    seed.review(250, event=False)
    seed.correction(251, event=False)
    seed.signature(252, event=False)
    seed.gather(260, events=False)
    document = verified(seed)
    rows = {e["ids"]["id"]: e for e in document["entries"] if e["name"].endswith(".row")}
    assert {e["name"] for e in rows.values()} == {
        "documents.row",
        "reviews.row",
        "corrections.row",
        "report_signatures.row",
        "geo_gathers.row",
    }
    assert rows[str(orphan_photo.id)]["detail"]["confirmed"] is True
    gap = finding(document, "gaps", "row_without_event")
    assert gap is not None and gap["count"] == 5  # the unconfirmed upload is not one
    unconfirmed = [e for e in rows.values() if e["detail"].get("confirmed") is False]
    assert len(unconfirmed) == 1 and unconfirmed[0]["status"] == "open"
    assert document["verdict"]["complete"] is False


def test_an_event_that_names_a_row_its_table_does_not_hold_is_a_gap() -> None:
    seed = clean_study()
    seed.documents.clear()
    document = verified(seed)
    gap = finding(document, "gaps", "event_row_missing")
    assert gap is not None and gap["count"] == 1
    assert gap["items"][0]["name"] == "document.uploaded"
    assert "documents has no row" in gap["items"][0]["reason"]


# ------------------------------------------------------------------ order


def test_equal_times_keep_the_rows_own_order_and_a_call_follows_the_events() -> None:
    seed = TraceSeed()
    for name in ("a.first", "b.second", "c.third"):
        seed.action(name, 10)  # the same instant: seq decides
    seed.call(10, run=None, activity=None, elapsed_ms=0)  # the same instant again
    seed.action("z.before", 9.999)
    document = build_trace(seed.rows())
    assert [e["name"] for e in document["entries"]] == [
        "z.before",
        "a.first",
        "b.second",
        "c.third",
        "chat gpt-test",
    ]
    assert len({e["at"] for e in document["entries"][1:]}) == 1


def test_rows_of_different_tables_interleave_by_time() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.result(run, "measure_rooms:r1", 63)  # a step with no end row (activity_results)
    seed.call(64.5, run=None, activity="site_draft", kind="localization", elapsed_ms=0, stage=None)
    seed.document(66, event=False)  # a row no event stands for
    document = verified(seed)
    names = [e["name"] for e in document["entries"]]
    order = [
        names.index(name)
        for name in (
            "export_report:r1",  # +62 s, an event
            "measure_rooms:r1",  # +63 s, activity_results
            "localization gpt-test",  # +64.5 s, llm_calls
            "export.written",  # +65 s, an event
            "documents.row",  # +66 s, documents
            "report.signed",  # +120 s, an event
        )
    ]
    assert order == sorted(order)
    top = [e["at"] for e in document["entries"] if e["depth"] == 0]
    assert top == sorted(top)


def test_a_step_is_placed_at_its_start_on_the_database_clock() -> None:
    seed = clean_study()
    step = entry_named(verified(seed), f"analyze_photo:{seed.documents[0].id}:r1")
    # The end row was written at +13 s with a 10 s duration: it began at +3 s.
    assert step["at"] == seed.at(3).isoformat() and step["recorded_at"] == seed.at(13).isoformat()
    assert step["duration_ms"] == 10_000
    assert step["detail"]["worker_started_at"] == seed.at(3).isoformat()
    assert step["step"] == {
        "activity": "analyze_photo",
        "activity_id": f"analyze_photo:{seed.documents[0].id}:r1",
        "attempt": 1,
    }
    assert step["run"] == {"id": str(seed.runs[0].id), "run_id": "temporal-1"}


# ------------------------------------------------------------------ calls under steps


def test_a_call_is_nested_under_the_one_attempt_whose_window_holds_it() -> None:
    seed = clean_study()
    document = verified(seed)
    step = entry_named(document, f"analyze_photo:{seed.documents[0].id}:r1")
    call = entry_named(document, "chat gpt-test")
    assert call["kind"] == "model_call" and call["depth"] == 1
    assert call["parent_seq"] == step["seq"] == call["seq"] - 1
    assert call["ids"]["parent_id"] == step["ids"]["id"]
    assert call["detail"]["attached_by"] == "window"
    assert call["step"] == step["step"]
    assert call["run"] == step["run"]
    assert call["at"] == seed.at(7).isoformat() and call["duration_ms"] == 2000
    # The step carries its calls' sum.
    assert step["detail"]["calls"]["model_calls"] == 1
    assert step["detail"]["calls"]["cost_usd"] == "0.012500"
    assert finding(document, "gaps", "call_unattached") is None


def test_among_attempts_running_at_once_the_calls_entity_picks_the_step() -> None:
    seed = TraceSeed()
    run = seed.run(1, ended=100)
    seed.stage(Stage.EXTRACTING, 2)
    photos = [uuid.uuid4() for _ in range(3)]
    for photo in photos:
        seed.step(run, f"analyze_photo:{photo}:r1", 3, 20)
    for photo in photos:
        seed.call(10, run=run, activity="analyze_photo", entity_id=photo)
    document = build_trace(seed.rows())
    calls = [e for e in document["entries"] if e["kind"] == "model_call"]
    assert [c["detail"]["attached_by"] for c in calls] == ["entity"] * 3
    for call in calls:
        parent = document["entries"][call["parent_seq"] - 1]
        assert call["ids"]["entity_id"] in parent["name"]
    assert document["matching"] == study_trace.MATCHING_RULE


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"run": None}, "the call names no run: it was made outside a workflow step"),
        ({"activity": None}, "the call names no activity"),
        ({"offset": 50}, "no recorded attempt of analyze_photo attempt 1"),
        ({"attempt": 2}, "no recorded attempt of analyze_photo attempt 2"),
        ({"activity": "measure_rooms"}, "no recorded attempt of measure_rooms attempt 1"),
        ({"entity": None}, "2 attempts of analyze_photo attempt 1"),
        ({"entity": "other"}, "0 of them name its entity"),
    ],
)
def test_a_call_that_cannot_be_proved_to_belong_stays_unattached_with_the_reason(
    change: dict[str, Any], reason: str
) -> None:
    seed = TraceSeed()
    run = seed.run(1, ended=100)
    seed.stage(Stage.EXTRACTING, 2)
    photos = [uuid.uuid4(), uuid.uuid4()]
    for photo in photos:
        seed.step(run, f"analyze_photo:{photo}:r1", 3, 20)
    entity = change.get("entity", photos[0])
    seed.call(
        change.get("offset", 10),
        run=change.get("run", run),
        activity=change.get("activity", "analyze_photo"),
        attempt=change.get("attempt", 1),
        entity_id=uuid.uuid4() if entity == "other" else entity,
    )
    document = build_trace(seed.rows())
    [call] = [e for e in document["entries"] if e["kind"] == "model_call"]
    assert call["depth"] == 0 and call["parent_seq"] is None
    assert reason in call["detail"]["unattached"]
    assert call["step"]["activity_id"] is None
    gap = finding(document, "gaps", "call_unattached")
    assert gap is not None and gap["open"] == 1
    assert gap["items"][0]["entry"] == call["seq"] and reason in gap["items"][0]["reason"]
    assert document["verdict"]["complete"] is False
    # The call is still counted.
    assert document["totals"]["study"]["model_calls"] == 1


def test_a_call_of_a_run_that_is_not_the_studys_is_unattached() -> None:
    seed = clean_study()
    call = seed.call(9, run=seed.runs[0], activity="analyze_photo")
    call.run_id = uuid.uuid4()
    [gap] = [g for g in verified(seed)["gaps"] if g["code"] == "call_unattached"]
    assert "is not one of the study's runs" in gap["items"][0]["reason"]


def test_a_paid_step_that_is_not_a_model_call_is_an_external_call() -> None:
    seed = clean_study()
    seed.call(10, run=seed.runs[0], activity="analyze_photo", kind="localization", cost="0.000700")
    document = verified(seed)
    external = entry_named(document, "localization gpt-test")
    assert external["kind"] == "external_call" and external["depth"] == 1
    assert document["totals"]["study"]["external_calls"] == 1
    assert document["totals"]["study"]["model_calls"] == 1


def test_a_calls_facts_are_the_ledgers_columns() -> None:
    seed = clean_study()
    call = seed.calls[0]
    detail = entry_named(verified(seed), "chat gpt-test")["detail"]
    assert detail["provider"] == "openai"
    assert (detail["requested_model"], detail["model"]) == ("gpt-test", "gpt-test-2026")
    assert (detail["prompt_name"], detail["prompt_version"]) == (
        "photo_countables",
        "photo_countables/v3",
    )
    assert (detail["input_tokens"], detail["output_tokens"]) == (1000, 100)
    assert detail["cache_read_input_tokens"] == 0 and detail["reasoning_output_tokens"] == 0
    assert detail["cost_usd"] == "0.012500" and detail["latency_ms"] == 2000
    assert detail["finish_reason"] == "stop"
    assert detail["request_uri"] == call.request_uri
    assert detail["request_sha256"] == call.request_sha256
    assert detail["response_uri"] == call.response_uri
    assert detail["response_sha256"] == call.response_sha256
    assert [f["check"] for f in detail["files"]] == ["ok", "ok"]
    # Everything a call's facts name is a column of the ledger's own listing or its rename.
    assert set(study_trace.call_facts(call)) >= {"kind", "provider", "model", "cost_usd"}


# ------------------------------------------------------------------ totals


def test_totals_add_up_per_stage_per_step_and_for_the_study() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.step(run, "measure_rooms:r1", 63, 2, attempt=1, outcome="failed", code="BASIS-X-001")
    seed.step(run, "measure_rooms:r1", 66, 1, attempt=2)
    seed.call(
        64, run=run, activity="measure_rooms", cost="0.100000", tokens=(5, 7), stage="exporting"
    )
    seed.call(
        64.5, run=None, activity="site_draft", cost="0.001200", kind="localization", stage=None
    )
    document = verified(seed)
    totals = document["totals"]
    study = totals["study"]
    assert study["entries"] == len(document["entries"])
    assert (study["steps"], study["step_attempts"], study["step_failures"]) == (3, 4, 1)
    assert study["step_ms"] == 10_000 + 4_000 + 2_000 + 1_000
    assert (study["model_calls"], study["external_calls"]) == (2, 1)
    assert (study["input_tokens"], study["output_tokens"]) == (1005, 107)
    assert study["cost_usd"] == "0.113700"
    assert study["span_ms"] == 200_000 and study["runs"] == 1
    assert sum(totals["by_kind"].values()) == study["entries"]
    for group in ("by_stage", "by_step"):
        lines = totals[group]
        assert sum(Decimal(line["cost_usd"]) for line in lines) == Decimal(study["cost_usd"])
        assert sum(line["model_calls"] + line["external_calls"] for line in lines) == 3
        assert sum(line["step_attempts"] for line in lines) == 4
        assert sum(line["step_failures"] for line in lines) == 1
    by_step = {line["activity"]: line for line in totals["by_step"]}
    assert by_step["measure_rooms"]["steps"] == 1
    assert by_step["measure_rooms"]["step_attempts"] == 2
    assert by_step["measure_rooms"]["step_ms_max"] == 2000
    assert by_step["site_draft"]["step_attempts"] == 0
    assert by_step["site_draft"]["external_calls"] == 1
    by_stage = {line["stage"]: line for line in totals["by_stage"]}
    assert by_stage["extracting"]["time_ms"] == 18_000
    assert by_stage["appraisal_review"]["review_wait_ms"] == 39_000
    assert by_stage["exporting"]["step_attempts"] == 3
    assert by_stage[None]["cost_usd"] == "0.001200"  # a call that names no stage is kept


def test_a_stage_visit_sits_on_its_stage_entered_entry() -> None:
    seed = clean_study()
    document = verified(seed)
    visits = [e for e in document["entries"] if e["name"] == "stage.entered"]
    assert [e["stage"] for e in visits] == [
        "extracting",
        "appraisal_review",
        "exporting",
        "completed",
    ]
    assert [e["duration_ms"] for e in visits] == [18_000, 41_000, 9_000, None]
    review = visits[1]["detail"]["visit"]
    assert review["decision"] == "approve" and review["review_wait_ms"] == 39_000
    assert visits[0]["detail"]["visit"]["step_attempts"] == 1


# ------------------------------------------------------------------ payloads


def test_payloads_are_inlined_only_when_asked_and_only_for_the_calls_asked() -> None:
    seed = clean_study()
    run = seed.runs[0]
    other = seed.call(11, run=run, activity="analyze_photo", entity_id=seed.documents[0].id)
    first = seed.calls[0]
    files = seed.files(keep=True)
    plain = build_trace(seed.rows(), files=files)
    assert all("payload" not in f for e in plain["entries"] for f in e["detail"].get("files", []))
    assert plain["payloads"]["requested"] is False and plain["payloads"]["included"] == 0
    document = build_trace(seed.rows(), files=files, payload_ids=[str(first.id)])
    by_call = {e["ids"]["call_id"]: e for e in document["entries"] if "call_id" in e["ids"]}
    request, response = by_call[str(first.id)]["detail"]["files"]
    assert request["payload"] == {
        "included": True,
        "truncated": False,
        "bytes": len(seed._payloads[str(first.id)][0] or b""),
        "bytes_included": len(seed._payloads[str(first.id)][0] or b""),
        "content": {"messages": [{"role": "user", "content": "count the doors"}]},
    }
    assert response["payload"]["content"] == {"output": "3 doors"}
    assert all("payload" not in f for f in by_call[str(other.id)]["detail"]["files"])
    assert document["payloads"]["included"] == 2 and document["payloads"]["requested"] is True
    # An upload or an export is never inlined, whatever is asked.
    upload = entry_named(document, "document.uploaded")
    assert "payload" not in upload["detail"]["files"][0]


def test_a_payload_over_the_cap_is_cut_and_marked_and_one_past_the_total_is_left_out() -> None:
    seed = clean_study()
    call = seed.calls[0]
    request = json.dumps({"messages": ["x" * 500]}).encode()
    response = b'{"output": "short"}'
    assert call.request_uri and call.response_uri
    call.request_sha256, call.response_sha256 = sha(request), sha(response)
    files = seed.files()
    files[call.request_uri] = FileRead(
        present=True, size=len(request), sha256=sha(request), content=request[:64], kept=True
    )
    files[call.response_uri] = FileRead(present=True, size=len(response), sha256=sha(response))
    document = build_trace(
        seed.rows(),
        files=files,
        payload_ids=[str(call.id)],
        max_payload_bytes=64,
        max_total_payload_bytes=64,
    )
    cut, left_out = entry_named(document, "chat gpt-test")["detail"]["files"]
    assert cut["check"] == "ok"  # the whole file was hashed, whatever was kept
    assert cut["payload"]["truncated"] is True and cut["payload"]["included"] is True
    assert cut["payload"]["bytes"] == len(request) and cut["payload"]["bytes_included"] == 64
    assert cut["payload"]["content"] == request[:64].decode()  # text: half a document is not JSON
    assert left_out["payload"] == {
        "included": False,
        "truncated": True,
        "bytes": len(response),
        "reason": "the total payload cap was reached before this file",
    }
    assert document["payloads"] == {
        "requested": True,
        "included": 1,
        "truncated": 1,
        "omitted": 1,
        "missing": 0,
        "bytes": 64,
        "max_bytes_each": 64,
        "max_bytes_total": 64,
    }


def test_a_stored_payload_that_is_not_json_is_inlined_as_text() -> None:
    seed = clean_study()
    call = seed.calls[0]
    assert call.request_uri
    files = seed.files(keep=True)
    files[call.request_uri] = stored(b"not json \xff", keep=True)
    call.request_sha256 = sha(b"not json \xff")
    document = build_trace(seed.rows(), files=files, payload_ids=[str(call.id)])
    request = entry_named(document, "chat gpt-test")["detail"]["files"][0]
    assert request["payload"]["content"] == "not json " + chr(0xFFFD) and request["check"] == "ok"


# ------------------------------------------------------------------ paging, vocabulary


def test_a_page_is_a_slice_with_the_whole_traces_totals_and_a_cursor() -> None:
    document = verified(clean_study())
    count = len(document["entries"])
    first = page(document, after=None, limit=5)
    assert [e["seq"] for e in first["entries"]] == [1, 2, 3, 4, 5] and first["next_cursor"] == 5
    assert first["totals"] == document["totals"] and first["verdict"] == document["verdict"]
    second = page(document, after=first["next_cursor"], limit=count)
    assert [e["seq"] for e in second["entries"]] == list(range(6, count + 1))
    assert second["next_cursor"] is None
    assert page(document, after=count + 50, limit=5)["entries"] == []
    assert len(document["entries"]) == count  # the document itself is not cut


def test_every_documented_event_type_has_a_kind_and_the_kinds_are_documented() -> None:
    text = DOC.read_text(encoding="utf-8")
    for kind in study_trace.KINDS:
        assert f"`{kind}`" in text, kind
    for name in study_trace.ENVELOPE:
        assert f"`{name}`" in text, name
    for code in (*study_trace.GAPS, *study_trace.PROBLEMS):
        assert f"`{code}`" in text, code
    assert "operator.trace_accessed" in (study_event_repository.__doc__ or "")
    assert study_trace.event_kind("activity.failed", "system") == "step"
    assert study_trace.event_kind("geo.source_failed", "system") == "gather"
    assert study_trace.event_kind("capture.requested", "engineer") == "capture"
    assert study_trace.event_kind("entity.corrected", "engineer") == "user_action"
    assert study_trace.event_kind("revision.carried", "system") == "system"
    assert study_trace.event_kind("unknown", "someone new") == "system"


def test_the_files_a_study_names_are_listed_from_its_rows() -> None:
    seed = clean_study()
    seed.document(7, confirmed=False)
    refs = referenced_files(seed.rows())
    assert sorted(ref.role for ref in refs) == [
        "assets_csv",
        "export",
        "report:report.pdf",
        "request",
        "response",
        "signed_report",
        "upload",
    ]
    assert {ref.uri for ref in refs} == set(seed.files())
    assert [ref.sha256 for ref in refs if ref.role == "assets_csv"] == [None]
