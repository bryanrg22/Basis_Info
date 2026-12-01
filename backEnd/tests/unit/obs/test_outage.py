"""``basis.obs.outage.RepeatedFailure``: a failure that repeats is logged once with its
traceback, then as a reminder line, then once when it ends, and the loop backs off
(EVAL_REPORT 113: a two-day database outage had been 11.5 million log lines)."""

from __future__ import annotations

import logging

import pytest

from basis.obs.outage import RepeatedFailure


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def boom(text: str = "database down") -> ConnectionError:
    try:
        raise ConnectionError(text)
    except ConnectionError as exc:
        return exc


def outage(clock: Clock, **kwargs: float) -> RepeatedFailure:
    return RepeatedFailure(logging.getLogger("test.outage"), "outbox poll", clock=clock, **kwargs)


def test_two_days_down_is_a_few_hundred_lines_not_millions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()
    o = outage(clock)
    caplog.set_level(logging.DEBUG, logger="test.outage")
    passes = 0
    while clock.now < 1000.0 + 2 * 86_400:  # the relay's 2 s poll, backed off, for two days
        o.failed(boom())
        passes += 1
        clock.now += o.delay(2.0)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    reminders = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(errors) == 1 and errors[0].exc_info is not None  # the traceback, once
    assert errors[0].getMessage() == "outbox poll failed"
    assert all(r.exc_info is None for r in reminders)  # one line each
    assert 570 <= len(reminders) <= 576  # every 5 minutes (a pass lands every 30 s): 2 days = 576
    assert passes < 6000  # polled every 30 s, not every 2 s (86,400 passes)
    last = reminders[-1]
    assert last.getMessage() == "outbox poll still failing"
    assert last.exception_type == "ConnectionError"  # type: ignore[attr-defined]
    assert passes - 10 <= last.failures <= passes  # type: ignore[attr-defined]  # within one interval
    assert 172_000 <= last.failing_seconds <= 172_800  # type: ignore[attr-defined]


def test_recovery_is_said_once_and_the_next_outage_starts_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()
    o = outage(clock)
    caplog.set_level(logging.DEBUG, logger="test.outage")
    o.succeeded()  # healthy from the start: nothing to say
    assert caplog.records == []
    for _ in range(3):
        o.failed(boom())
        clock.now += 10
    o.succeeded()
    o.succeeded()
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("ERROR", "outbox poll failed"),
        ("INFO", "outbox poll recovered"),
    ]
    recovered = caplog.records[-1]
    assert recovered.failures == 3 and recovered.failing_seconds == 30  # type: ignore[attr-defined]
    assert o.failures == 0 and o.delay(2.0) == 2.0
    caplog.clear()
    o.failed(boom("down again"))  # a new outage: its own traceback
    assert [r.levelname for r in caplog.records] == ["ERROR"]
    assert "down again" in str(caplog.records[0].exc_info)


def test_a_different_error_in_the_same_run_is_named_in_the_reminder(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = Clock()
    o = outage(clock, remind_every=60)
    caplog.set_level(logging.DEBUG, logger="test.outage")
    o.failed(boom())
    clock.now += 59
    o.failed(TimeoutError("slow"))  # inside the reminder interval: counted, not logged
    assert len(caplog.records) == 1
    clock.now += 1
    o.failed(TimeoutError("slow"))
    assert caplog.records[-1].exception_type == "TimeoutError"  # type: ignore[attr-defined]
    assert caplog.records[-1].failures == 3  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("interval", "failures", "expected"),
    [
        (2.0, 0, 2.0),  # healthy: the loop's own interval
        (2.0, 1, 4.0),
        (2.0, 2, 8.0),
        (2.0, 3, 16.0),
        (2.0, 4, 30.0),  # capped
        (2.0, 500, 30.0),  # no overflow however long it lasts
        (60.0, 1, 60.0),  # an interval above the cap is never shortened
        (0.01, 3, 0.08),
    ],
)
def test_the_wait_doubles_to_a_cap_and_never_drops_below_the_interval(
    interval: float, failures: int, expected: float
) -> None:
    o = outage(Clock())
    for _ in range(failures):
        o.failed(boom())
    assert o.delay(interval) == pytest.approx(expected)


def test_bad_settings_are_refused() -> None:
    for kwargs in ({"remind_every": 0.0}, {"max_delay": -1.0}):
        with pytest.raises(ValueError, match="must be positive"):
            RepeatedFailure(logging.getLogger("test.outage"), "x", **kwargs)
