"""The trace shows every attempt of a model call and never calls a call complete when one of
its attempts is missing (EVAL_REPORT 168, ``basis.audit.study_trace``).

Synthetic rows (``tracetest_support``): ``seed.call(..., logical=, call_attempt=,
followed_by=)`` writes one ``llm_calls`` row an attempt as :mod:`basis.llm.attempts` does
since this section; ``call_attempt=None`` writes a row as before (one row for the whole call).
What is protected: the attempts of a retried call are each an entry, linked, numbered and
summed with no change to the cost; a call whose attempts do not run 1 to n with one final row
is a gap (each way that can happen); a call recorded before is a gap of its own, so the
verdict is never ``complete`` on a call that could have hidden failed attempts.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from tracetest_support import TraceSeed, clean_study

from basis.audit import trace_console
from basis.audit.study_trace import build_trace

CALL_GAPS = (
    "call_attempts_not_recorded",
    "call_attempt_missing",
    "call_final_missing",
    "call_attempts_inconsistent",
)


def trace(seed: TraceSeed) -> dict[str, Any]:
    return build_trace(seed.rows(), files=seed.files())


def codes(document: dict[str, Any], group: str) -> list[str]:
    return [f["code"] for f in document[group]]


def finding(document: dict[str, Any], group: str, code: str) -> dict[str, Any]:
    [found] = [f for f in document[group] if f["code"] == code]
    return dict(found)


def calls(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in document["entries"] if e["kind"] == "model_call"]


def retried_study(final_status: str = "ok") -> tuple[TraceSeed, uuid.UUID]:
    """The clean study plus one call on the export step that was rate limited, retried,
    rate limited again, sent to the other host and answered (``final_status`` ``ok``), or
    failed there too (``error``, no usage)."""
    seed = clean_study()
    run = seed.runs[0]
    logical = uuid.uuid4()
    no_usage: dict[str, Any] = {"tokens": (0, 0), "status": "error"}
    seed.call(
        62.5, run=run, activity="export_report", logical=logical, call_attempt=1,
        followed_by="retry", error_kind="rate_limited", http_status=429, elapsed_ms=200,
        stage="exporting", **no_usage,
    )  # fmt: skip
    seed.call(
        63.0, run=run, activity="export_report", logical=logical, call_attempt=2,
        followed_by="fallback", error_kind="rate_limited", http_status=429, elapsed_ms=200,
        stage="exporting", **no_usage,
    )  # fmt: skip
    if final_status == "ok":
        seed.call(65.0, run=run, activity="export_report", logical=logical, call_attempt=3,
                  stage="exporting", elapsed_ms=1500)  # fmt: skip
    else:
        seed.call(
            65.0, run=run, activity="export_report", logical=logical, call_attempt=3,
            error_kind="server_error", http_status=503, stage="exporting", elapsed_ms=1500,
            **no_usage,
        )  # fmt: skip
    return seed, logical


# ------------------------------------------------------------------ the regression


def test_a_clean_study_with_attempt_rows_is_complete_and_unchanged() -> None:
    document = trace(clean_study())
    assert document["verdict"]["complete"] is True and document["verdict"]["healthy"] is True
    [call] = calls(document)
    detail = call["detail"]
    assert (detail["call_attempt"], detail["followed_by"], detail["developer_only"]) == (
        1,
        None,
        False,
    )
    assert detail["usage_reported"] is True and call["ids"]["logical_call_id"]
    assert call["name"] == "chat gpt-test"
    study = document["totals"]["study"]
    assert (study["retried_attempts"], study["cancelled_calls"], study["developer_only_calls"]) == (
        0,
        0,
        0,
    )


# ------------------------------------------------------------------ every attempt shown


def test_each_attempt_is_an_entry_linked_numbered_and_the_cost_is_the_answers() -> None:
    plain = trace(clean_study())
    seed, logical = retried_study()
    document = trace(seed)
    attempts = [e for e in calls(document) if e["ids"].get("logical_call_id") == str(logical)]
    assert [e["detail"]["call_attempt"] for e in attempts] == [1, 2, 3]
    assert [e["detail"]["followed_by"] for e in attempts] == ["retry", "fallback", None]
    assert [e["status"] for e in attempts] == ["error", "error", "ok"]
    assert [e["detail"]["http_status"] for e in attempts] == [429, 429, None]
    assert [e["detail"]["usage_reported"] for e in attempts] == [False, False, True]
    assert [e["name"] for e in attempts] == [
        "chat gpt-test", "chat gpt-test attempt 2", "chat gpt-test attempt 3"
    ]  # fmt: skip
    # Nested under the export step like any call of it.
    parents = {document["entries"][e["parent_seq"] - 1]["name"] for e in attempts}
    assert parents == {"export_report:r1"}
    # The failed attempts cost nothing: the study's cost is the clean one plus one answer.
    study = document["totals"]["study"]
    assert Decimal(study["cost_usd"]) == Decimal(plain["totals"]["study"]["cost_usd"]) + Decimal(
        "0.012500"
    )
    assert (study["model_calls"], study["retried_attempts"], study["developer_only_calls"]) == (
        4,
        2,
        2,
    )
    # The two failures are listed, and resolved: attempt 3 of the call answered.
    failed = finding(document, "problems", "call_failed")
    assert failed["count"] == 2 and failed["open"] == 0
    assert all("attempt 3 of the call answered" in i["reason"] for i in failed["items"])
    assert not set(codes(document, "gaps")) & set(CALL_GAPS)
    assert document["verdict"]["complete"] is True and document["verdict"]["healthy"] is True


def test_a_call_whose_every_attempt_failed_is_an_open_problem_until_its_step_completes() -> None:
    seed, _ = retried_study(final_status="error")
    document = trace(seed)
    failed = finding(document, "problems", "call_failed")
    assert failed["count"] == 3
    # The export step completed (the caller handled the failure), so they are resolved; a
    # call whose step did not complete stays open (below).
    assert failed["open"] == 0
    seed.calls[-1].activity = "no_such_step"
    seed.calls[-1].logical_call_id = uuid.uuid4()
    seed.calls[-1].call_attempt = 1
    alone = finding(trace(seed), "problems", "call_failed")
    assert alone["open"] == 1


def test_a_cancelled_attempt_reads_cancelled_and_is_not_a_failure() -> None:
    seed = clean_study()
    seed.call(64, run=seed.runs[0], activity="export_report", status="cancelled",
              tokens=(0, 0), error_kind="cancelled", stage="exporting")  # fmt: skip
    document = trace(seed)
    [cancelled] = [e for e in calls(document) if e["status"] == "cancelled"]
    assert cancelled["detail"]["developer_only"] is True
    assert "call_failed" not in codes(document, "problems")
    assert document["totals"]["study"]["cancelled_calls"] == 1


# ------------------------------------------------------------------ no false positive


def test_a_call_recorded_before_is_a_gap_so_the_trace_is_never_complete() -> None:
    seed = clean_study()
    seed.calls[0].logical_call_id = None
    seed.calls[0].call_attempt = None
    document = trace(seed)
    gap = finding(document, "gaps", "call_attempts_not_recorded")
    assert gap["open"] == 1 and "one row for the whole call" in gap["items"][0]["reason"]
    assert document["verdict"]["complete"] is False


def test_a_legacy_seed_lists_every_call_as_not_recorded() -> None:
    seed = TraceSeed(legacy=True)
    run = seed.run(1, ended=100)
    seed.step(run, "analyze_photo:x:r1", 3, 10)
    seed.call(9, run=run, activity="analyze_photo")
    seed.call(10, run=run, activity="analyze_photo")
    assert finding(trace(seed), "gaps", "call_attempts_not_recorded")["count"] == 2


def test_an_external_step_is_not_listed_as_a_model_call_without_attempts() -> None:
    seed = clean_study()
    seed.call(64, run=seed.runs[0], activity="export_report", kind="localization",
              stage="exporting")  # fmt: skip
    assert "call_attempts_not_recorded" not in codes(trace(seed), "gaps")


def test_a_missing_middle_attempt_is_a_gap() -> None:
    seed, logical = retried_study()
    del seed.calls[-2]  # attempt 2's row was never written
    document = trace(seed)
    gap = finding(document, "gaps", "call_attempt_missing")
    assert gap["open"] == 1 and "attempt 2 of 3 has no row" in gap["items"][0]["reason"]
    assert document["verdict"]["complete"] is False


def test_a_missing_first_attempt_is_a_gap() -> None:
    seed, _ = retried_study()
    del seed.calls[-3]
    assert (
        "attempt 1 of 3"
        in finding(trace(seed), "gaps", "call_attempt_missing")["items"][0]["reason"]
    )


def test_a_call_with_no_final_row_is_a_gap() -> None:
    seed, _ = retried_study()
    del seed.calls[-1]  # in flight, or its worker stopped
    document = trace(seed)
    gap = finding(document, "gaps", "call_final_missing")
    assert gap["open"] == 1 and "fallback" in gap["items"][0]["reason"]
    assert document["verdict"]["complete"] is False


def test_two_final_rows_are_inconsistent() -> None:
    seed, _ = retried_study()
    seed.calls[-2].followed_by = None
    reasons = [
        i["reason"] for i in finding(trace(seed), "gaps", "call_attempts_inconsistent")["items"]
    ]
    assert any("2 rows each say they ended the call" in r for r in reasons)


def test_an_attempt_after_the_final_one_is_inconsistent() -> None:
    seed, _ = retried_study()
    seed.calls[-1].followed_by = "retry"
    seed.calls[-2].followed_by = None
    reasons = [
        i["reason"] for i in finding(trace(seed), "gaps", "call_attempts_inconsistent")["items"]
    ]
    assert any("comes after the attempt that ended the call (2)" in r for r in reasons)


def test_a_duplicated_attempt_number_is_inconsistent() -> None:
    seed, _ = retried_study()
    seed.calls[-2].call_attempt = 1
    document = trace(seed)
    reasons = [
        i["reason"] for i in finding(document, "gaps", "call_attempts_inconsistent")["items"]
    ]
    assert any("attempt 1 has more than one row" in r for r in reasons)
    assert "call_attempt_missing" in codes(document, "gaps")  # and 2 is now missing


def test_the_console_names_the_attempts() -> None:
    seed, _ = retried_study()
    text = "\n".join(trace_console.render(trace(seed), shown=None))
    assert "chat gpt-test attempt 3" in text
    assert "A model call none of whose rows could be written" in text


def test_a_failed_attempt_is_resolved_by_a_later_answer_even_outside_a_completed_step() -> None:
    seed, _ = retried_study()
    for call in seed.calls[-3:]:
        call.activity = "no_such_step"  # no step attempt to complete: only the answer resolves
    failed = finding(trace(seed), "problems", "call_failed")
    assert failed["count"] == 2 and failed["open"] == 0
    seed.calls[-1].status = "error"
    seed.calls[-1].error_kind = "server_error"
    assert finding(trace(seed), "problems", "call_failed")["open"] == 3
