"""The console view of a study's trace (``basis.audit.trace_console``): one aligned line an
entry, calls indented under their step, and an ending that cannot be read as "all good" when
it is not: problems, gaps, what is not checked, and the verdict last."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from tracetest_support import clean_study

from basis.audit import trace_console
from basis.audit.study_trace import build_trace
from basis.audit.trace_console import HEADER, duration, elapsed, entry_line, render, short


def test_the_view_is_one_aligned_line_an_entry_with_calls_under_their_step() -> None:
    seed = clean_study()
    document = build_trace(seed.rows(), files=seed.files())
    lines = render(document)
    start = lines.index(HEADER)
    rows = lines[start + 1 : start + 1 + len(document["entries"])]
    assert len(rows) == len(document["entries"])
    step = next(line for line in rows if "analyze_photo:" in line)
    call = rows[rows.index(step) + 1]
    # Every line starts with the time and the elapsed time since the first entry.
    assert rows[0].startswith("2026-12-01 12:00:00.000  +00:00:00.000  user_action")
    assert step.startswith("2026-12-01 12:00:03.000  +00:00:03.000  step ")
    assert call.startswith("2026-12-01 12:00:07.000  +00:00:07.000  model_call ")
    photo = str(seed.documents[0].id)
    assert f"analyze_photo:{photo[:8]}:r1" in step and photo not in step  # ids cut short
    assert "  chat gpt-test photo_countables/v3" in call  # indented under its step
    name_at = HEADER.index("NAME")
    assert step[name_at] != " " and call[name_at : name_at + 2] == "  "
    # Who, the attempt, the duration, tokens in/out, cost, the status.
    assert step.split()[-6:] == ["system", "1", "10.00s", "1000/100", "0.0125", "ok"]
    # A call names the engineer whose request caused it (EVAL_REPORT 166).
    assert call.split()[-6:] == ["Ada", "1", "2.00s", "1000/100", "0.0125", "ok"]
    assert "Ada" in rows[0] and rows[0].rstrip().endswith("-")
    assert any("stage.entered extracting r1" in line for line in rows)


def test_a_failed_line_carries_its_code_and_an_unattached_call_says_so() -> None:
    seed = clean_study()
    run = seed.runs[0]
    seed.step(run, "measure_rooms:r1", 63, 1, outcome="failed", code="BASIS-PROVIDER-007")
    seed.call(64.5, run=None, activity="site_draft", kind="localization", stage=None)
    lines = render(build_trace(seed.rows(), files=seed.files()))
    failed = next(line for line in lines if "  step " in line and "measure_rooms:r1" in line)
    assert failed.rstrip().endswith("error BASIS-PROVIDER-007")
    loose = next(line for line in lines if "localization gpt-test" in line)
    assert "[unattached] localization gpt-test" in loose and "external_call" in loose


def test_the_view_ends_with_problems_gaps_what_is_not_checked_and_the_verdict() -> None:
    seed = clean_study()
    seed.step(seed.runs[0], "measure_rooms:r1", 63, 1, outcome="failed", code="BASIS-X-001")
    seed.result(seed.runs[0], "price_assets:r1", 64)
    document = build_trace(seed.rows(), files=seed.files())
    lines = render(document)
    text = "\n".join(lines)
    order = [
        text.index("\nTOTALS"),
        text.index("\nBY STAGE"),
        text.index("\nBY STEP"),
        text.index("\nPROBLEMS (what the rows say went wrong): 1 (1 open)"),
        text.index("\nGAPS (what this trace cannot show, or what does not add up): 1 (1 open)"),
        text.index("\nNOT CHECKED (no gap above does not mean these are fine)"),
        text.index("\nVERDICT  NOT COMPLETE: 1 open gap. NOT HEALTHY: 1 open problem."),
    ]
    assert order == sorted(order)
    assert lines[-1].startswith("VERDICT  ")
    assert "  step_failed: 1 (1 open). " in text and "  step_open: 1 (1 open). " in text
    entry = next(e for e in document["entries"] if e["status"] == "open")
    assert f"#{entry['seq']}  open      price_assets:r1 was started at" in text
    for statement in (*document["not_checked"], *document["known_limits"]):
        assert f"  - {statement}" in text


def test_a_clean_trace_still_prints_what_is_not_checked_and_unopened_files() -> None:
    seed = clean_study()
    checked = "\n".join(render(build_trace(seed.rows(), files=seed.files())))
    assert "PROBLEMS (what the rows say went wrong): none" in checked
    assert "GAPS (what this trace cannot show, or what does not add up): none" in checked
    assert "NOT CHECKED (no gap above does not mean these are fine)" in checked
    assert checked.endswith("VERDICT  COMPLETE: no open gap. HEALTHY: no open problem.")
    unopened = render(build_trace(seed.rows()))
    assert unopened[-1] == (
        "VERDICT  NOT COMPLETE: 1 open gap. HEALTHY: no open problem. "
        "Stored files were NOT opened (--verify)."
    )


def test_a_long_finding_shows_its_first_entries_and_counts_the_rest() -> None:
    seed = clean_study()
    for index in range(9):
        seed.action("convention.promoted", 63 + index / 100, request_id=None)
    document = build_trace(seed.rows(), files=seed.files())
    brief = "\n".join(render(document))
    assert brief.count(") has no request id") == trace_console.ITEMS_SHOWN
    assert "... and 4 more of this code (--every-finding prints them; --out writes them)" in brief
    every = "\n".join(render(document, shown=None))
    assert every.count(") has no request id") == 9
    assert "more of this code" not in every


def test_the_exit_status_is_zero_only_for_a_complete_healthy_trace() -> None:
    seed = clean_study()
    assert trace_console.exit_status(build_trace(seed.rows(), files=seed.files())) == 0
    assert trace_console.exit_status(build_trace(seed.rows())) == 1
    seed.gather(130, status="failed")
    assert trace_console.exit_status(build_trace(seed.rows(), files=seed.files())) == 1


@pytest.mark.parametrize(
    ("argv", "status"),
    [
        (["not-a-uuid"], 2),
        ([], 2),
        (["8d3f0f0e-5a4e-4f43-9e55-0d3c7e1c2a11", "--interval", "0"], 2),
        (["8d3f0f0e-5a4e-4f43-9e55-0d3c7e1c2a11", "--max-payload-bytes", "-1"], 2),
    ],
)
def test_a_bad_argument_is_refused_before_anything_is_read(argv: list[str], status: int) -> None:
    try:
        assert trace_console.main(argv) == status
    except SystemExit as stop:  # argparse's own refusal
        assert stop.code == status


def test_the_small_formats() -> None:
    assert [duration(ms) for ms in (None, 0, 999, 1000, 59_999, 60_000, 3_599_999, 3_600_000)] == [
        "-",
        "0ms",
        "999ms",
        "1.00s",
        "60.00s",
        "1m00s",
        "59m59s",
        "1h00m",
    ]
    assert elapsed(0) == "+00:00:00.000" and elapsed(-1500) == "-00:00:01.500"
    assert elapsed(90_061_001) == "+1d01:01:01.001"
    assert short("x 8d3f0f0e-5a4e-4f43-9e55-0d3c7e1c2a11 y") == "x 8d3f0f0e y"
    first = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    entry = build_trace(clean_study().rows())["entries"][0]
    assert entry_line(entry, first) == entry_line(entry, first)
    assert len(entry_line(entry, None).split()[2]) > 0
