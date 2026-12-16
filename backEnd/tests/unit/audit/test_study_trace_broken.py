"""A trace never looks complete or healthy when it is not (EVAL_REPORT 164).

Every test starts from the same study, in which nothing is wrong and nothing is missing
(``clean_study``: complete and healthy with its files opened), breaks one real thing, and
checks that the trace says so: the verdict flips, and the finding names the entry and the
reason. ``only`` also checks that nothing else was reported, so a finding is the break's own.
The same breaks made in PostgreSQL and in storage are ``tests/integration/db/
test_study_trace_rows.py``.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from tracetest_support import TraceSeed, clean_study, entry_named, sha, stored

from basis.audit.study_trace import MAX_ITEMS_PER_CODE, build_trace
from basis.audit.trace_files import FileRead
from basis.db.enums import Stage, StudyStatus
from basis.db.models import Alert, ClientError
from basis.db.repositories.study_trace import LateRow, SeqHoles


def trace(
    seed: TraceSeed, files: dict[str, FileRead] | None = None, **options: Any
) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files() if files is None else files, **options)


def only(document: dict[str, Any], group: str, code: str, *, count: int = 1) -> dict[str, Any]:
    """The one finding of the document (nothing else in ``gaps`` or ``problems``), with
    ``count`` items; the verdict agrees with it."""
    other = "problems" if group == "gaps" else "gaps"
    assert document[other] == [], document[other]
    assert [f["code"] for f in document[group]] == [code], document[group]
    [found] = document[group]
    assert found["count"] == count == len(found["items"])
    verdict = document["verdict"]
    assert verdict["complete"] is (group != "gaps" or found["open"] == 0)
    assert verdict["healthy"] is (group != "problems" or found["open"] == 0)
    assert verdict["open_gaps" if group == "gaps" else "open_problems"] == found["open"]
    for item in found["items"]:
        assert item["reason"]
    return dict(found)


def names(document: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    """The entry a finding's item names."""
    entry = document["entries"][item["entry"] - 1]
    assert entry["seq"] == item["entry"] and entry["name"] == item["name"]
    assert entry["ids"]["id"] == item["id"]
    return dict(entry)


def test_the_starting_study_is_complete_and_healthy() -> None:
    document = trace(clean_study())
    assert document["verdict"]["complete"] is True and document["verdict"]["healthy"] is True


# ------------------------------------------------------------------ steps


def test_a_step_that_started_and_never_ended_is_an_open_entry_and_an_open_gap() -> None:
    seed = clean_study()
    run = seed.runs[0]
    # The worker claimed the step (activity_results, as run_once does) and was killed: no
    # end row was ever written by the interceptor.
    seed.result(run, "measure_rooms:r1", 63)
    document = trace(seed)
    assert document["verdict"]["complete"] is False
    gap = only(document, "gaps", "step_open")
    entry = names(document, gap["items"][0])
    assert entry["kind"] == "step" and entry["status"] == "open"
    assert entry["name"] == "measure_rooms:r1" and entry["duration_ms"] is None
    assert entry["ids"]["source"] == "activity_results"
    assert entry["step"] == {
        "activity": "measure_rooms",
        "activity_id": "measure_rooms:r1",
        "attempt": None,
    }
    assert "was started at" in gap["items"][0]["reason"]
    assert "has no end row" in gap["items"][0]["reason"]
    # It is not counted as an attempt that ended.
    assert document["totals"]["study"]["step_attempts"] == 2


def test_a_call_made_inside_a_step_that_never_ended_is_shown_under_it() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.result(run, "measure_rooms:r1", 63)
    seed.call(64, run=run, activity="measure_rooms", elapsed_ms=500, stage="exporting")
    document = trace(seed)
    opened = entry_named(document, "measure_rooms:r1")
    [call] = [e for e in document["entries"] if e["parent_seq"] == opened["seq"]]
    assert (
        call["detail"]["attached_by"] == "window"
        and call["step"]["activity_id"] == "measure_rooms:r1"
    )
    assert [g["code"] for g in document["gaps"]] == ["step_open"]


def test_a_failed_step_is_an_open_problem_with_its_code() -> None:
    seed = clean_study()
    seed.step(
        seed.runs[0],
        "measure_rooms:r1",
        63,
        1,
        outcome="failed",
        code="BASIS-PROVIDER-007",
        error="ProviderUnavailable: [BASIS-PROVIDER-007] 503",
    )
    document = trace(seed)
    problem = only(document, "problems", "step_failed")
    entry = names(document, problem["items"][0])
    assert (entry["status"], entry["code"]) == ("error", "BASIS-PROVIDER-007")
    assert entry["detail"]["error"] == "ProviderUnavailable: [BASIS-PROVIDER-007] 503"
    assert problem["items"][0]["open"] is True
    assert "attempt 1 failed with BASIS-PROVIDER-007" in problem["items"][0]["reason"]
    assert "no later attempt of this step completed" in problem["items"][0]["reason"]
    assert document["verdict"]["healthy"] is False
    assert document["totals"]["study"]["step_failures"] == 1


def test_a_failed_attempt_retried_with_success_shows_both_attempts() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.step(
        run, "measure_rooms:r1", 63, 1, attempt=1, outcome="failed", code="BASIS-PROVIDER-007"
    )
    seed.step(run, "measure_rooms:r1", 65, 2, attempt=2)
    document = trace(seed)
    attempts = [e for e in document["entries"] if e["name"] == "measure_rooms:r1"]
    assert [(e["step"]["attempt"], e["status"]) for e in attempts] == [(1, "error"), (2, "ok")]
    problem = only(document, "problems", "step_failed")
    assert problem["open"] == 0 and problem["items"][0]["open"] is False
    assert problem["items"][0]["entry"] == attempts[0]["seq"]
    assert "attempt 2 completed" in problem["items"][0]["reason"]
    # Resolved: the study is healthy, and the failure is still on the page.
    assert document["verdict"]["healthy"] is True
    by_step = {line["activity"]: line for line in document["totals"]["by_step"]}
    assert by_step["measure_rooms"]["step_attempts"] == 2
    assert by_step["measure_rooms"]["step_failures"] == 1


def test_a_cancelled_attempt_is_a_problem_of_its_own() -> None:
    seed = clean_study()
    seed.step(seed.runs[0], "measure_rooms:r1", 63, 1, outcome="cancelled", code="BASIS-WF-002")
    problem = only(trace(seed), "problems", "step_cancelled")
    assert "was cancelled with BASIS-WF-002" in problem["items"][0]["reason"]


def test_a_recorded_second_attempt_with_no_first_one_is_a_gap() -> None:
    seed = clean_study()
    seed.step(seed.runs[0], "measure_rooms:r1", 65, 2, attempt=3)
    document = trace(seed)
    gap = only(document, "gaps", "step_attempt_missing", count=2)
    assert [i["reason"].rsplit(" ", 4)[-4:] for i in gap["items"]] == [
        ["attempt", "1", "is", "not"],
        ["attempt", "2", "is", "not"],
    ]
    assert names(document, gap["items"][0])["name"] == "measure_rooms:r1"


def test_a_step_the_results_table_calls_done_with_no_end_row_is_a_gap() -> None:
    seed = clean_study()
    seed.result(seed.runs[0], "measure_rooms:r1", 63, status="completed")
    document = trace(seed)
    gap = only(document, "gaps", "step_end_not_recorded")
    entry = names(document, gap["items"][0])
    assert entry["status"] is None and entry["detail"]["result_status"] == "completed"
    assert "the timeline has no such end row" in gap["items"][0]["reason"]


def test_an_end_row_with_no_duration_is_a_gap() -> None:
    seed = clean_study()
    event = seed.step(seed.runs[0], "measure_rooms:r1", 63, 1)
    event.duration_ms = None
    event.started_at = None
    gap = only(trace(seed), "gaps", "step_without_timing")
    assert "no start or no duration" in gap["items"][0]["reason"]


# ------------------------------------------------------------------ calls and their files


@pytest.mark.parametrize("which", ["request", "response"])
def test_a_call_whose_stored_file_is_gone_is_a_gap_naming_the_call(which: str) -> None:
    seed = clean_study()
    call = seed.calls[0]
    uri = call.request_uri if which == "request" else call.response_uri
    assert uri is not None
    files = seed.files()
    files[uri] = FileRead(present=False)
    document = trace(seed, files)
    gap = only(document, "gaps", "file_missing")
    entry = names(document, gap["items"][0])
    assert entry["ids"]["call_id"] == str(call.id)
    assert gap["items"][0]["reason"] == f"{which} {uri} is not in storage"
    checks = {f["role"]: f["check"] for f in entry["detail"]["files"]}
    assert checks[which] == "missing" and set(checks.values()) == {"missing", "ok"}


@pytest.mark.parametrize("which", ["request", "response"])
def test_a_call_whose_stored_bytes_changed_is_a_gap_with_both_hashes(which: str) -> None:
    seed = clean_study()
    call = seed.calls[0]
    uri = call.request_uri if which == "request" else call.response_uri
    recorded = call.request_sha256 if which == "request" else call.response_sha256
    assert uri is not None
    files = seed.files()
    files[uri] = stored(b'{"edited": "afterwards"}')
    document = trace(seed, files)
    gap = only(document, "gaps", "file_hash_mismatch")
    entry = names(document, gap["items"][0])
    assert recorded in gap["items"][0]["reason"]
    assert sha(b'{"edited": "afterwards"}') in gap["items"][0]["reason"]
    [changed] = [f for f in entry["detail"]["files"] if f["role"] == which]
    assert changed["check"] == "mismatch"
    assert changed["actual_sha256"] == sha(b'{"edited": "afterwards"}')
    assert changed["sha256"] == recorded


def test_a_changed_payload_is_reported_when_it_is_inlined_too() -> None:
    seed = clean_study()
    call = seed.calls[0]
    assert call.request_uri
    files = seed.files(keep=True)
    files[call.request_uri] = stored(b'{"edited": true}', keep=True)
    document = trace(seed, files, payload_ids=[str(call.id)])
    request = entry_named(document, "chat gpt-test")["detail"]["files"][0]
    assert request["check"] == "mismatch" and request["payload"]["content"] == {"edited": True}
    only(document, "gaps", "file_hash_mismatch")


def test_a_file_storage_could_not_read_is_a_gap_not_a_pass() -> None:
    seed = clean_study()
    call = seed.calls[0]
    assert call.response_uri
    files = seed.files()
    files[call.response_uri] = FileRead(present=False, error="StorageError")
    gap = only(trace(seed, files), "gaps", "file_unreadable")
    assert "StorageError on reading it" in gap["items"][0]["reason"]


def test_a_call_that_stored_no_request_or_response_is_a_gap() -> None:
    seed = clean_study()
    seed.call(
        10,
        run=seed.runs[0],
        activity="analyze_photo",
        entity_id=seed.documents[0].id,
        payloads=(None, b'{"output": "x"}'),
    )
    document = trace(seed)
    gap = only(document, "gaps", "call_payload_not_stored")
    assert "no stored request" in gap["items"][0]["reason"]
    entry = names(document, gap["items"][0])
    assert entry["detail"]["request_uri"] is None and entry["detail"]["response_uri"]
    assert [f["role"] for f in entry["detail"]["files"]] == ["response"]


def test_a_call_that_belongs_to_no_recorded_step_is_a_gap() -> None:
    seed = clean_study()
    seed.call(64, run=seed.runs[0], activity="measure_rooms", stage="exporting")
    document = trace(seed)
    gap = only(document, "gaps", "call_unattached")
    entry = names(document, gap["items"][0])
    assert entry["kind"] == "model_call" and entry["depth"] == 0
    assert "no recorded attempt of measure_rooms attempt 1" in gap["items"][0]["reason"]
    assert entry["detail"]["unattached"] in gap["items"][0]["reason"]


def test_a_failed_call_is_a_problem_until_its_step_completes() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.step(run, "measure_rooms:r1", 63, 2)
    seed.call(64, run=run, activity="measure_rooms", status="error", stage="exporting")
    document = trace(seed)
    problem = only(document, "problems", "call_failed")
    assert problem["open"] == 0 and "its step attempt completed" in problem["items"][0]["reason"]
    assert names(document, problem["items"][0])["status"] == "error"
    assert document["totals"]["study"]["call_errors"] == 1
    # The same failed call with no completed step around it stays open.
    alone = clean_study()
    alone.call(64, run=None, activity="site_draft", status="error", stage=None)
    opened = build_trace(alone.rows(), files=alone.files())
    [failed] = [p for p in opened["problems"] if p["code"] == "call_failed"]
    assert failed["open"] == 1 and opened["verdict"]["healthy"] is False


def test_files_that_were_not_all_opened_are_never_complete() -> None:
    seed = clean_study()
    files = seed.files()
    del files[seed.signatures[0].pdf_uri]
    document = trace(seed, files)
    gap = only(document, "gaps", "files_not_checked")
    assert gap["items"][0]["entry"] is None
    assert "1 of the 7 stored files" in gap["items"][0]["reason"]
    assert document["verdict"]["files_checked"] is False
    assert entry_named(document, "report.signed")["detail"]["files"][0]["check"] == "not_checked"


# ------------------------------------------------------------------ runs and stages


def test_a_run_with_no_run_ended_is_an_open_gap() -> None:
    seed = TraceSeed(status=StudyStatus.WAITING_REVIEW)
    seed.action("study.created", 0)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    seed.step(run, "list_photos", 3, 1)
    seed.stage(Stage.APPRAISAL_REVIEW, 5)
    document = build_trace(seed.rows())
    gap = only(document, "gaps", "run_open")
    assert names(document, gap["items"][0])["name"] == "run.started"
    assert (
        "the runs row has no ended_at, and there is no run.ended event" in gap["items"][0]["reason"]
    )
    assert document["study"]["runs"][0]["ended_at"] is None
    assert document["verdict"]["complete"] is False


def test_a_run_whose_row_ended_and_whose_event_is_missing_is_still_a_gap() -> None:
    seed = clean_study()
    seed.events[:] = [e for e in seed.events if e.event_type != "run.ended"]
    gap = only(trace(seed), "gaps", "run_open")
    assert "the runs row has ended_at, and there is no run.ended event" in gap["items"][0]["reason"]


def test_a_run_the_events_and_the_table_disagree_about_is_a_gap() -> None:
    seed = clean_study()
    seed.event("run.started", 150, workflow_id="study-wf", run_id="temporal-unknown")
    document = trace(seed)
    gap = only(document, "gaps", "run_record_mismatch")
    assert "temporal-unknown, which the runs table does not hold" in gap["items"][0]["reason"]
    assert names(document, gap["items"][0])["run"] == {"id": None, "run_id": "temporal-unknown"}
    headless = clean_study()
    headless.events[:] = [e for e in headless.events if e.event_type != "run.started"]
    missing = only(trace(headless), "gaps", "run_record_mismatch")
    assert "has no run.started event" in missing["items"][0]["reason"]


def test_a_run_that_did_not_complete_is_a_problem_until_a_later_run_follows() -> None:
    seed = clean_study()
    seed.runs[0].outcome = "failed"
    [ended] = [e for e in seed.events if e.event_type == "run.ended"]
    ended.detail = {"outcome": "failed"}
    document = trace(seed)
    problem = only(document, "problems", "run_not_completed")
    assert problem["open"] == 1 and names(document, problem["items"][0])["status"] == "error"
    seed.run(300, ended=400)
    later = trace(seed)
    [resolved] = later["problems"]
    assert resolved["open"] == 0 and "a later run followed" in resolved["items"][0]["reason"]


def test_a_run_with_no_recorded_workflow_version_is_a_gap() -> None:
    seed = clean_study()
    seed.runs[0].workflow_version = "unknown"
    gap = only(trace(seed), "gaps", "run_version_unknown")
    assert "workflow_version is 'unknown'" in gap["items"][0]["reason"]


def test_a_processing_stage_with_no_step_under_it_is_a_gap() -> None:
    seed = clean_study()
    # The study went through assets_processing for a minute and nothing ran in it.
    seed.stage(Stage.ASSETS_PROCESSING, 66)
    seed.stage(Stage.ASSETS_REVIEW, 67)  # a review stage with no step is expected
    document = trace(seed)
    gap = only(document, "gaps", "stage_without_steps")
    entry = names(document, gap["items"][0])
    assert (entry["name"], entry["stage"]) == ("stage.entered", "assets_processing")
    assert "no step attempt began in between" in gap["items"][0]["reason"]
    assert entry["detail"]["visit"]["step_attempts"] == 0


def test_a_processing_stage_the_study_is_still_in_with_nothing_under_it_is_a_gap() -> None:
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    seed.read_at = seed.at(30)
    document = build_trace(seed.rows())
    codes = {g["code"]: g for g in document["gaps"]}
    assert set(codes) == {"run_open", "stage_without_steps"}
    assert "is still the study's stage" in codes["stage_without_steps"]["items"][0]["reason"]
    assert run.ended_at is None


def test_silence_in_a_processing_stage_is_a_gap_and_in_a_review_it_is_not() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.stage(Stage.ASSETS_PROCESSING, 130)
    seed.step(run, "process_assets:r1", 131, 1)
    seed.step(run, "process_assets:r2", 131 + 400, 1)  # 399 s of nothing in between
    seed.stage(Stage.ASSETS_REVIEW, 540)
    seed.runs[0].ended_at = seed.at(5000)
    [ended] = [e for e in seed.events if e.event_type == "run.ended"]
    ended.created_at = seed.at(5000)  # an hour at the review gate: expected silence
    document = trace(seed)
    gap = only(document, "gaps", "quiet_range")
    assert names(document, gap["items"][0])["name"] == "process_assets:r1"
    assert "nothing recorded for 399000 ms" in gap["items"][0]["reason"]
    assert "while the study was in assets_processing" in gap["items"][0]["reason"]
    assert trace(seed, quiet_ms=400_000)["gaps"] == []


def test_a_processing_study_that_has_gone_silent_is_a_gap() -> None:
    seed = TraceSeed(status=StudyStatus.PROCESSING)
    run = seed.run(1, ended=None)
    seed.stage(Stage.EXTRACTING, 2)
    seed.step(run, "list_photos", 3, 1)
    seed.read_at = seed.at(4) + timedelta(minutes=30)
    document = build_trace(seed.rows())
    [quiet] = [g for g in document["gaps"] if g["code"] == "quiet_range"]
    assert (
        "the study is processing and nothing has been recorded for 1800000 ms"
        in (quiet["items"][0]["reason"])
    )
    seed.read_at = seed.at(10)
    assert "quiet_range" not in {g["code"] for g in build_trace(seed.rows())["gaps"]}


def test_a_failed_stage_and_a_failed_study_are_problems() -> None:
    seed = clean_study()
    seed.event("stage.failed", 64, stage=Stage.EXPORTING, revision=1, code="BASIS-EXPORT-003")
    document = trace(seed)
    problem = only(document, "problems", "stage_failed")
    assert problem["open"] == 0  # the study moved on to completed afterwards
    assert (
        "exporting failed with BASIS-EXPORT-003; the study moved on"
        in problem["items"][0]["reason"]
    )
    stuck = clean_study()
    stuck.events[:] = [e for e in stuck.events if e.created_at < stuck.at(64)]
    stuck.signatures.clear()
    stuck.event("stage.failed", 64, stage=Stage.EXPORTING, revision=1, code="BASIS-EXPORT-003")
    stuck.study.status = StudyStatus.FAILED
    stuck.study.failure_code = "BASIS-EXPORT-003"
    found = {p["code"]: p for p in trace(stuck)["problems"]}
    assert found["stage_failed"]["open"] == 1 and found["study_failed"]["open"] == 1
    assert (
        "the study is failed with BASIS-EXPORT-003" in found["study_failed"]["items"][0]["reason"]
    )


def test_a_stalled_study_and_refused_corrections_are_problems() -> None:
    seed = clean_study()
    seed.study.status = StudyStatus.STALLED
    seed.event(
        "corrections.refused",
        60.5,
        stage=Stage.APPRAISAL_REVIEW,
        revision=1,
        code="BASIS-REVIEW-012",
    )
    document = trace(seed)
    found = {p["code"]: p for p in document["problems"]}
    assert set(found) == {"study_stalled", "corrections_refused"} and document["gaps"] == []
    assert found["study_stalled"]["items"][0]["reason"] == "the study is stalled"
    refused = names(document, found["corrections_refused"]["items"][0])
    assert refused["name"] == "corrections.refused" and refused["code"] == "BASIS-REVIEW-012"
    assert document["verdict"]["healthy"] is False and document["verdict"]["open_problems"] == 2


# ------------------------------------------------------------------ gathers and captures


@pytest.mark.parametrize("word", ["gather", "capture"])
def test_a_failed_gather_or_capture_is_an_open_problem(word: str) -> None:
    seed = clean_study()
    make = seed.gather if word == "gather" else seed.capture
    row = make(130, status="failed", code="BASIS-GEO-009")
    document = trace(seed)
    [problem] = document["problems"]
    assert problem["code"] == f"{word}_failed" and problem["open"] == 1
    entry = names(document, problem["items"][0])
    assert entry["name"] == ("geo.failed" if word == "gather" else "capture.failed")
    assert entry["status"] == "error" and entry["code"] == "BASIS-GEO-009"
    assert entry["ids"][f"{word}_id"] == str(row.id)
    assert entry["detail"][word]["status"] == "failed" and entry["duration_ms"] == 20_000 + (
        0 if word == "gather" else 10_000
    )
    assert f"{word} {row.id} failed with BASIS-GEO-009" in problem["items"][0]["reason"]
    assert document["verdict"]["healthy"] is False
    # Its worker's steps are not recorded: said for every gather and capture.
    assert [g["code"] for g in document["gaps"]] == ["worker_steps_not_recorded"]


@pytest.mark.parametrize(
    ("word", "status"),
    [("gather", "running"), ("gather", "queued"), ("capture", "running"), ("capture", "waiting")],
)
def test_a_gather_or_capture_that_has_not_finished_is_an_open_gap(word: str, status: str) -> None:
    seed = clean_study()
    make = seed.gather if word == "gather" else seed.capture
    row = make(130, status=status)
    document = trace(seed)
    found = {g["code"]: g for g in document["gaps"]}
    # A gather still queued has not started: there are no steps between a start and an end to
    # miss (EVAL_REPORT 167). Every row that started and recorded no step is still reported.
    unstepped = set() if status == "queued" else {"worker_steps_not_recorded"}
    assert set(found) == {f"{word}_open"} | unstepped
    gap = found[f"{word}_open"]
    entry = names(document, gap["items"][0])
    assert entry["status"] == "open" and entry["duration_ms"] is None
    assert entry["detail"][word]["status"] == status
    assert f"{word} {row.id} is {status} since" in gap["items"][0]["reason"]
    assert document["verdict"]["complete"] is False


def test_one_failed_source_of_a_gather_that_went_on_is_a_problem() -> None:
    seed = clean_study()
    seed.gather(
        130,
        sources=[
            {"source": "us-naip", "kind": "imagery", "status": "ok", "seconds": 3.2},
            {
                "source": "county-parcels",
                "kind": "parcel",
                "status": "failed",
                "code": "BASIS-GEO-004",
            },
        ],
    )
    document = trace(seed)
    [problem] = document["problems"]
    assert problem["code"] == "gather_source_failed"
    assert (
        problem["items"][0]["reason"] == "source county-parcels (parcel) failed with BASIS-GEO-004"
    )
    entry = names(document, problem["items"][0])
    assert entry["name"] == "geo.completed" and len(entry["detail"]["gather"]["sources"]) == 2
    # The point the gather was taken around is never in the trace.
    assert "lat" not in entry["detail"]["gather"] and "lon" not in entry["detail"]["gather"]


def test_a_part_of_a_capture_that_failed_is_a_problem() -> None:
    seed = clean_study()
    capture = seed.capture(130)
    seed.event(
        "capture.part_failed",
        140,
        entity_type="capture",
        entity_id=capture.id,
        code="BASIS-CAPTURE-019",
        detail={"capture_id": str(capture.id), "part": "street_level"},
    )
    [problem] = trace(seed)["problems"]
    assert problem["code"] == "capture_part_failed"
    assert (
        problem["items"][0]["reason"]
        == "capture part street_level did not work (BASIS-CAPTURE-019)"
    )


# ------------------------------------------------------------------ exports


def test_an_export_that_is_not_in_storage_is_a_gap() -> None:
    seed = clean_study()
    [export] = [e for e in seed.events if e.event_type == "export.written"]
    files = seed.files()
    files[export.detail["uri"]] = FileRead(present=False)
    document = trace(seed, files)
    gap = only(document, "gaps", "file_missing")
    assert names(document, gap["items"][0])["name"] == "export.written"
    assert gap["items"][0]["reason"] == f"export {export.detail['uri']} is not in storage"


def test_an_export_whose_bytes_differ_from_export_written_is_a_gap() -> None:
    seed = clean_study()
    [export] = [e for e in seed.events if e.event_type == "export.written"]
    files = seed.files()
    files[export.detail["uri"]] = stored(b'{"format": 1, "edited": true}')
    document = trace(seed, files)
    gap = only(document, "gaps", "file_hash_mismatch")
    entry = names(document, gap["items"][0])
    assert entry["kind"] == "output" and export.detail["sha256"] in gap["items"][0]["reason"]
    checks = {f["role"]: f["check"] for f in entry["detail"]["files"]}
    assert checks == {"export": "mismatch", "assets_csv": "no_hash", "report:report.pdf": "ok"}


def test_a_report_file_and_a_signed_report_are_checked_like_the_export() -> None:
    seed = clean_study()
    [export] = [e for e in seed.events if e.event_type == "export.written"]
    files = seed.files()
    files[export.detail["report"]["files"]["report.pdf"]["uri"]] = stored(b"%PDF other")
    files[seed.signatures[0].pdf_uri] = FileRead(present=False)
    document = trace(seed, files)
    found = {g["code"]: g for g in document["gaps"]}
    assert set(found) == {"file_missing", "file_hash_mismatch"}
    assert names(document, found["file_missing"]["items"][0])["name"] == "report.signed"
    assert "report:report.pdf" in found["file_hash_mismatch"]["items"][0]["reason"]


# ------------------------------------------------------------------ the timeline itself


def test_a_hole_in_seq_names_the_event_before_it() -> None:
    seed = clean_study()
    rows = seed.rows()
    seed.renumber = False
    after = sorted(seed.events, key=lambda e: e.seq)
    for event in after[5:]:
        event.seq += 3  # three values nobody holds, after the fifth event
    seed.seq_holes = SeqHoles(count=3, values=(106, 107, 108))
    document = trace(seed)
    gap = only(document, "gaps", "event_seq_hole")
    entry = names(document, gap["items"][0])
    assert entry["ids"]["event_seq"] == 105
    assert gap["items"][0]["reason"] == (
        "after event seq 105: seq 106 to 108 (3) belong to no row of any study"
    )
    assert len(rows.events) == len(after)


def test_holes_past_the_listed_ones_are_still_counted() -> None:
    seed = clean_study()
    seed.rows()
    seed.renumber = False
    for event in seed.events:
        if event.seq > 105:
            event.seq += 500
    seed.seq_holes = SeqHoles(count=500, values=tuple(range(106, 306)))
    gap = only(trace(seed), "gaps", "event_seq_hole", count=2)
    assert gap["items"][0]["reason"].startswith("after event seq 105: seq 106 to 305 (200)")
    assert gap["items"][1]["entry"] is None and "300 more seq values" in gap["items"][1]["reason"]


def test_events_whose_seq_and_time_disagree_are_no_gap() -> None:
    """``created_at`` is when the row's transaction began and ``seq`` when it was inserted:
    a writer that began first and inserted second disagrees with no fault (EVAL_REPORT 167;
    section 164 reported it, and every healthy lifecycle run then had one)."""
    seed = clean_study()
    seed.rows()
    seed.renumber = False
    ordered = sorted(seed.events, key=lambda e: e.seq)
    first, second = ordered[3], ordered[4]
    first.seq, second.seq = second.seq, first.seq  # the later row got the lower seq
    document = trace(seed)
    assert document["gaps"] == [] and document["verdict"]["complete"] is True


def test_a_row_read_again_below_what_was_read_is_said_resolved() -> None:
    """A re-read that found a row committed below the last ``seq`` read (``--follow``):
    the trace has it, and says a reader by ``seq`` alone would not."""
    seed = clean_study()
    rows = seed.rows()
    late = sorted(rows.events, key=lambda e: e.seq)[2]
    rows = replace(rows, late=(LateRow("study_events", str(late.id), late.seq, "seq 99"),))
    document = build_trace(rows, files=seed.files())
    [gap] = document["gaps"]
    assert gap["code"] == "event_out_of_order" and gap["open"] == 0
    assert document["verdict"]["complete"] is True and document["problems"] == []
    assert gap["items"][0]["reason"].startswith(
        f"event seq {late.seq} became visible after seq 99 had been read"
    )
    assert names(document, gap["items"][0])["ids"]["event_seq"] == late.seq


def test_an_engineers_event_with_no_user_or_no_request_id_is_a_gap() -> None:
    seed = clean_study()
    seed.event("entity.corrected", 62, actor_type="engineer", request_id="req-x")
    seed.action("convention.promoted", 63, request_id=None)
    document = trace(seed)
    found = {g["code"]: g for g in document["gaps"]}
    assert set(found) == {"event_without_actor", "action_without_request_id"}
    assert names(document, found["event_without_actor"]["items"][0])["name"] == "entity.corrected"
    assert (
        "is an engineer's and names no user" in found["event_without_actor"]["items"][0]["reason"]
    )
    assert names(document, found["action_without_request_id"]["items"][0])["name"] == (
        "convention.promoted"
    )


# ------------------------------------------------------------------ the study


def test_a_purged_study_says_its_files_are_gone_and_keeps_checking_the_exports() -> None:
    seed = clean_study()
    seed.study.purged_at = seed.at(5000)
    files = seed.files()
    call = seed.calls[0]
    assert call.request_uri and call.response_uri
    for uri in (call.request_uri, call.response_uri, seed.documents[0].gcs_uri):
        files[uri] = FileRead(present=False)  # the purge deleted them
    document = trace(seed, files, payload_ids=[str(call.id)])
    gap = only(document, "gaps", "files_purged")
    assert gap["items"][0]["entry"] is None and "the exports were kept" in gap["items"][0]["reason"]
    request = entry_named(document, "chat gpt-test")["detail"]["files"][0]
    assert request["check"] == "purged"
    assert request["payload"] == {
        "included": False,
        "truncated": False,
        "reason": "the file was not read",
    }
    assert document["payloads"]["missing"] == 2
    assert document["study"]["purged_at"] == seed.at(5000).isoformat()
    # An export the purge keeps is still a gap when it is gone.
    files[seed.signatures[0].pdf_uri] = FileRead(present=False)
    assert {g["code"] for g in trace(seed, files)["gaps"]} == {"files_purged", "file_missing"}


def test_an_alert_and_a_browser_error_are_problems() -> None:
    seed = clean_study()
    alert = Alert(
        id=uuid.uuid4(),
        key="study_failed:x",
        kind="study_failed",
        study_id=seed.study.id,
        outbox_id=uuid.uuid4(),
        payload={"code": "BASIS-WF-001"},
        created_at=seed.at(64),
    )
    seed.alerts.append(alert)
    error = ClientError(
        id=uuid.uuid4(),
        seq=1,
        event_id=uuid.uuid4(),
        occurred_at=seed.at(30),
        user_id=seed.user.id,
        org_id=seed.org.id,
        study_id=seed.study.id,
        kind="api",
        message="request failed",
        code="BASIS-API-001",
        http_status=500,
        request_id="req-failed",
        created_at=seed.at(31),
    )
    seed.client_errors.append(error)
    seed.action(
        "client.error",
        31,
        entity_type="client_error",
        entity_id=error.id,
        code="BASIS-API-001",
        detail={"kind": "api", "screen": "rooms"},
    )
    document = trace(seed)
    found = {p["code"]: p for p in document["problems"]}
    assert set(found) == {"alert", "client_error"} and document["gaps"] == []
    assert found["alert"]["open"] == 0  # the study is no longer failed
    raised = names(document, found["alert"]["items"][0])
    assert (raised["kind"], raised["name"], raised["code"]) == (
        "alert",
        "alert.study_failed",
        "BASIS-WF-001",
    )
    seen = names(document, found["client_error"]["items"][0])
    assert seen["kind"] == "client_error" and seen["ids"]["client_error_id"] == str(error.id)
    assert found["client_error"]["items"][0]["reason"] == "a browser error on rooms (BASIS-API-001)"
    assert document["verdict"]["healthy"] is False


def test_a_browser_error_record_with_no_event_gets_an_entry_and_both_findings() -> None:
    seed = clean_study()
    seed.client_errors.append(
        ClientError(
            id=uuid.uuid4(),
            seq=1,
            event_id=uuid.uuid4(),
            occurred_at=seed.at(30),
            user_id=seed.user.id,
            study_id=seed.study.id,
            kind="study_input",
            message="the living area is missing",
            request_id="req-failed",
            created_at=seed.at(31),
        )
    )
    document = trace(seed)
    entry = entry_named(document, "client_errors.study_input")
    assert entry["request_id"] is None and entry["detail"]["failed_request_id"] == "req-failed"
    assert [g["code"] for g in document["gaps"]] == ["row_without_event"]
    assert [p["code"] for p in document["problems"]] == ["client_error"]


def test_a_finding_lists_at_most_two_hundred_entries_and_counts_them_all() -> None:
    seed = clean_study()
    for index in range(MAX_ITEMS_PER_CODE + 25):
        seed.action("convention.promoted", 63 + index / 1000, request_id=None)
    gap = trace(seed)["gaps"][0]
    assert gap["code"] == "action_without_request_id"
    assert (gap["count"], gap["open"], len(gap["items"]), gap["more"]) == (225, 225, 200, 25)
