"""The trace reads the start of every attempt and the steps of a gather or a capture
(EVAL_REPORT 167, ``basis.audit.study_trace``).

Synthetic rows (``tracetest_support``): ``TraceSeed(starts=True)`` writes each attempt's
``activity.started`` row as the worker's interceptor does since this section, and
``work_step`` writes the ``geo.step_*`` / ``capture.step_*`` rows of :mod:`basis.worker.
work_steps`. What is protected: an attempt that started and never ended is said for every
attempt number, not only the first; a step's start and its end are one attempt, not two; a
gather or capture whose steps are recorded no longer carries ``worker_steps_not_recorded``,
and one written before (no step rows) still does.
"""

from __future__ import annotations

from typing import Any

from tracetest_support import TraceSeed, clean_study, entry_named

from basis.audit import trace_console
from basis.audit.study_trace import build_trace


def trace(seed: TraceSeed) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files())


def codes(document: dict[str, Any], group: str) -> list[str]:
    return [f["code"] for f in document[group]]


def item_entry(document: dict[str, Any], finding: dict[str, Any]) -> dict[str, Any]:
    entry = document["entries"][finding["items"][0]["entry"] - 1]
    assert entry["seq"] == finding["items"][0]["entry"]
    return dict(entry)


def finding(document: dict[str, Any], group: str, code: str) -> dict[str, Any]:
    [found] = [f for f in document[group] if f["code"] == code]
    return dict(found)


# ------------------------------------------------------------------ attempt starts


def test_a_study_whose_attempts_record_their_starts_is_complete_and_counts_each_attempt_once():
    plain = trace(clean_study())
    started = trace(clean_study(starts=True))
    assert started["verdict"]["complete"] is True and started["verdict"]["healthy"] is True
    assert started["gaps"] == [] and started["problems"] == []
    # Two more entries (the two starts), the same attempts, steps, time and requests.
    assert len(started["entries"]) == len(plain["entries"]) + 2
    for key in ("steps", "step_attempts", "step_failures", "step_ms", "model_calls"):
        assert started["totals"]["study"][key] == plain["totals"]["study"][key], key
    assert started["totals"]["by_step"] == plain["totals"]["by_step"]
    assert [r["steps"] for r in started["requests"]] == [r["steps"] for r in plain["requests"]]
    assert started["totals"]["by_event"]["activity.started"] == 2
    # The start and its end name each other; the start has no status of its own.
    starts = [e for e in started["entries"] if e["detail"].get("event") == "activity.started"]
    ends = {e["ids"]["id"]: e for e in started["entries"] if e["kind"] == "step"}
    for start in starts:
        assert start["status"] is None and start["duration_ms"] is None
        end = ends[start["ids"]["end_id"]]
        assert end["ids"]["start_id"] == start["ids"]["id"]
        assert end["step"]["attempt"] == start["step"]["attempt"]
        assert start["seq"] < end["seq"]
    # The call stays under its attempt's end row, not under the start.
    [call] = [e for e in started["entries"] if e["kind"] == "model_call"]
    parent = started["entries"][call["parent_seq"] - 1]
    assert parent["kind"] == "step" and parent["ids"]["start_id"] in {
        s["ids"]["id"] for s in starts
    }


def test_attempt_two_that_started_and_never_ended_is_an_open_step_naming_attempt_two() -> None:
    seed = clean_study(starts=True)
    run = seed.runs[0]
    # Attempt 1 failed (start and end rows); attempt 2 started and its worker was killed.
    seed.step(run, "measure_rooms:r1", 63, 2, outcome="failed", code="BASIS-WF-001")
    seed.start(run, "measure_rooms:r1", 70, attempt=2)
    document = trace(seed)
    assert document["verdict"]["complete"] is False and document["verdict"]["healthy"] is False
    assert codes(document, "gaps") == ["step_open"]
    gap = finding(document, "gaps", "step_open")
    assert gap["count"] == 1  # once: not again from activity_results
    entry = item_entry(document, gap)
    assert entry["status"] == "open" and entry["step"]["attempt"] == 2
    assert entry["ids"]["source"] == "study_events"
    assert "measure_rooms:r1 attempt 2 was started at" in gap["items"][0]["reason"]
    # Attempt 1's failure is open: no later attempt completed.
    problem = finding(document, "problems", "step_failed")
    assert problem["open"] == 1 and "no later attempt" in problem["items"][0]["reason"]


def test_an_open_attempt_is_said_once_when_the_results_table_also_says_running() -> None:
    seed = clean_study(starts=True)
    run = seed.runs[0]
    seed.result(run, "measure_rooms:r1", 63)  # run_once's claim, still running
    seed.start(run, "measure_rooms:r1", 63, attempt=1)
    document = trace(seed)
    gap = finding(document, "gaps", "step_open")
    assert gap["count"] == 1
    assert item_entry(document, gap)["ids"]["source"] == "study_events"


def test_a_killed_attempt_whose_retry_completed_is_still_an_open_gap() -> None:
    seed = clean_study(starts=True)
    run = seed.runs[0]
    seed.start(run, "measure_rooms:r1", 63, attempt=1)  # killed: no end row
    seed.step(run, "measure_rooms:r1", 80, 3, attempt=2)
    document = trace(seed)
    gap = finding(document, "gaps", "step_open")
    assert "attempt 1 was started" in gap["items"][0]["reason"]
    assert "(attempt 2 ended after it)" in gap["items"][0]["reason"]
    assert gap["open"] == 1  # what attempt 1 did is still not on the record
    assert document["problems"] == []


def test_a_call_inside_an_open_later_attempt_is_nested_under_its_start() -> None:
    seed = clean_study(starts=True)
    run = seed.runs[0]
    seed.step(run, "measure_rooms:r1", 63, 2, outcome="failed")
    seed.start(run, "measure_rooms:r1", 70, attempt=2)
    seed.call(72, run=run, activity="measure_rooms", attempt=2, elapsed_ms=500)
    document = trace(seed)
    [opened] = [e for e in document["entries"] if e["status"] == "open"]
    children = [e for e in document["entries"] if e["parent_seq"] == opened["seq"]]
    assert len(children) == 1 and children[0]["detail"]["attached_by"] == "window"
    assert "call_unattached" not in codes(document, "gaps")


def test_an_end_row_with_no_start_is_a_gap_only_where_the_run_records_starts() -> None:
    seed = clean_study(starts=True)
    run = seed.runs[0]
    seed.starts = False
    seed.step(run, "measure_rooms:r1", 63, 2)  # its start row's write failed
    document = trace(seed)
    assert codes(document, "gaps") == ["step_start_not_recorded"]
    assert "measure_rooms:r1 attempt 1" in document["gaps"][0]["items"][0]["reason"]
    # A run written before EVAL_REPORT 167 (no start rows at all): no such gap.
    old = clean_study()
    old.step(old.runs[0], "measure_rooms:r1", 63, 2)
    assert trace(old)["gaps"] == []


def test_the_console_marks_a_start_line() -> None:
    document = trace(clean_study(starts=True))
    lines = [
        trace_console.entry_line(e, None)
        for e in document["entries"]
        if e["detail"].get("event") == "activity.started"
    ]
    assert len(lines) == 2 and all("(start)" in line for line in lines)


# ------------------------------------------------------------------ gathers and captures


def test_a_gather_whose_steps_are_recorded_has_no_worker_steps_gap() -> None:
    seed = clean_study()
    row = seed.gather(130, seconds=20)
    attempt = seed.work_step(row, "gather_public_geo", 131, 19, level="attempt")
    seed.work_step(row, "parcels", 132, 2, parent=attempt, source="az-parcels")
    seed.work_step(row, "imagery", 134, 3, parent=attempt, source="us-naip", outcome="blank")
    document = trace(seed)
    assert document["verdict"]["complete"] is True, document["gaps"]
    assert document["verdict"]["healthy"] is True, document["problems"]
    parcels = [e for e in document["entries"] if e["name"] == "parcels az-parcels"]
    assert [e["detail"]["event"] for e in parcels] == ["geo.step_started", "geo.step_ended"]
    start, end = parcels
    assert start["kind"] == end["kind"] == "gather"
    assert end["status"] == "ok" and end["duration_ms"] == 2000
    assert end["ids"]["gather_id"] == str(row.id) and end["step"]["attempt"] == 1
    assert end["ids"]["start_id"] == start["ids"]["id"]
    assert document["totals"]["by_event"]["geo.step_ended"] == 3
    # The gather's row facts stay on its terminal event, not on a step.
    completed = entry_named(document, "geo.completed")
    assert completed["detail"]["gather"]["status"] == "succeeded"


def test_a_gather_written_before_its_steps_were_recorded_still_reports_the_gap() -> None:
    seed = clean_study()
    seed.gather(130, seconds=20)
    document = trace(seed)
    assert codes(document, "gaps") == ["worker_steps_not_recorded"]


def test_a_gather_step_that_started_and_never_ended_is_an_open_step() -> None:
    seed = clean_study()
    row = seed.gather(130, status="running")
    attempt = seed.work_step(row, "gather_public_geo", 131, None, level="attempt", attempt=2)
    seed.work_step(row, "lidar source", 133, None, parent=attempt, attempt=2, source="usgs")
    document = trace(seed)
    gap = finding(document, "gaps", "step_open")
    assert gap["count"] == 2
    reasons = " | ".join(i["reason"] for i in gap["items"])
    assert f"gather {row.id}: step lidar source usgs (attempt 2) was started at" in reasons
    assert "worker_steps_not_recorded" not in codes(document, "gaps")
    assert "gather_open" in codes(document, "gaps")
    opened = [e for e in document["entries"] if e["status"] == "open"]
    assert {e["name"] for e in opened} >= {"lidar source usgs", "gather_public_geo"}


def test_a_step_left_open_in_a_finished_gather_says_the_gather_ended() -> None:
    seed = clean_study()
    row = seed.gather(130, seconds=20)
    seed.work_step(row, "parcels", 131, None, source="az-parcels")  # attempt 1 killed
    seed.work_step(row, "parcels", 140, 1, attempt=2, source="az-parcels")
    document = trace(seed)
    gap = finding(document, "gaps", "step_open")
    assert gap["count"] == 1 and "; the gather is succeeded" in gap["items"][0]["reason"]


def test_a_failed_gather_attempt_is_a_problem_resolved_by_a_later_attempt() -> None:
    seed = clean_study()
    row = seed.gather(130, seconds=60)
    seed.work_step(
        row, "gather_public_geo", 131, 5, level="attempt", outcome="error", code="BASIS-GEO-015"
    )
    seed.work_step(row, "gather_public_geo", 150, 30, level="attempt", attempt=2)
    document = trace(seed)
    problem = finding(document, "problems", "step_failed")
    assert problem["open"] == 0 and "a later attempt ended ok" in problem["items"][0]["reason"]
    assert document["verdict"]["healthy"] is True
    # Without the later attempt it stays open.
    seed2 = clean_study()
    row2 = seed2.gather(130, status="failed", code="BASIS-GEO-015")
    seed2.work_step(row2, "gather_public_geo", 131, 5, level="attempt", outcome="error")
    problem2 = finding(trace(seed2), "problems", "step_failed")
    assert problem2["open"] == 1


def test_a_failed_source_step_is_an_error_entry_and_the_rows_source_problem_stays() -> None:
    seed = clean_study()
    failed = {
        "source": "az-parcels",
        "kind": "parcels",
        "status": "failed",
        "code": "BASIS-GEO-003",
    }
    row = seed.gather(130, seconds=20, sources=[failed])
    seed.work_step(
        row, "parcels", 131, 1, source="az-parcels", outcome="failed", code="BASIS-GEO-003"
    )
    document = trace(seed)
    end = [e for e in document["entries"] if e["detail"].get("event") == "geo.step_ended"][0]
    assert end["status"] == "error" and end["code"] == "BASIS-GEO-003"
    assert finding(document, "problems", "gather_source_failed")["open"] == 1
    assert "step_failed" not in codes(document, "problems")  # a source, not an attempt


def test_a_step_end_with_no_start_in_a_capture_is_a_gap() -> None:
    seed = clean_study()
    row = seed.capture(130)
    seed.work_step(row, "capture_property", 131, 29, level="attempt")
    seed.work_step(row, "view", 132, 2, started=False)
    document = trace(seed)
    assert codes(document, "gaps") == ["step_start_not_recorded"]
    assert document["gaps"][0]["items"][0]["reason"].startswith(f"capture {row.id}: step view")


def test_a_paused_capture_step_is_neither_ok_nor_an_error() -> None:
    seed = clean_study()
    row = seed.capture(130, status="waiting")
    seed.work_step(row, "locate", 131, 2, outcome="paused", code="BASIS-CAPTURE-003")
    document = trace(seed)
    [end] = [e for e in document["entries"] if e["detail"].get("event") == "capture.step_ended"]
    assert end["status"] is None and end["code"] == "BASIS-CAPTURE-003"
    assert codes(document, "gaps") == ["capture_open"]


def test_a_queued_gather_that_never_started_has_no_worker_steps_gap() -> None:
    seed = clean_study()
    seed.gather(130, status="queued")
    assert codes(trace(seed), "gaps") == ["gather_open"]


def test_an_attempt_that_returned_a_failed_gather_is_said_once_as_the_gathers_failure() -> None:
    seed = clean_study()
    row = seed.gather(130, status="failed", code="BASIS-GEO-009")
    seed.work_step(row, "gather_public_geo", 131, 5, level="attempt", outcome="failed")
    document = trace(seed)
    assert codes(document, "problems") == ["gather_failed"]
    [end] = [e for e in document["entries"] if e["detail"].get("event") == "geo.step_ended"]
    assert end["status"] == "error"  # the entry still reads as an error


def test_the_fail_activity_ending_ok_does_not_resolve_the_failed_gather_attempts() -> None:
    """Found by the geo worker's lifecycle test: the fail activity's attempt ends ok after the
    gather's attempts failed, and is another activity."""
    seed = clean_study()
    row = seed.gather(130, status="failed", code="BASIS-GEO-015", seconds=40)
    seed.work_step(row, "gather_public_geo", 131, 5, level="attempt", outcome="error")
    seed.work_step(row, "fail_public_geo", 150, 1, level="attempt")
    problem = finding(trace(seed), "problems", "step_failed")
    assert problem["open"] == 1 and "no later attempt ended ok" in problem["items"][0]["reason"]


def test_an_attempt_with_no_request_is_said_once_not_for_its_start_too() -> None:
    """Found in the before-and-after console run: the start rows doubled
    step_without_request_id. An attempt is said by its end row, or by its start while open."""
    plain = TraceSeed(legacy=True)
    started = TraceSeed(legacy=True, starts=True)
    for seed in (plain, started):
        run = seed.run(1, ended=200)
        seed.step(run, "list_photos", 3, 1)
        seed.step(run, "measure_rooms:r1", 5, 2)
    started.start(started.runs[0], "measure_rooms:r1", 50, attempt=2)  # open
    count = {
        name: finding(trace(seed), "gaps", "step_without_request_id")["count"]
        for name, seed in (("plain", plain), ("started", started))
    }
    assert count == {"plain": 2, "started": 3}
