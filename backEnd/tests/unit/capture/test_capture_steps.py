"""A capture's steps on the study's timeline (EVAL_REPORT 167, ``basis.worker.work_steps``).

The capture runner with the scripted browser and the in-memory store (``test_runner``'s): the
page load is a ``locate`` step (the pin check inside it), every view a ``view`` step with its
label; a blank render ends its view as ``failed`` with its code; a timeout and a browser crash
end their step as ``error`` with the capture's codes; a block signal ends it ``paused``; every
row names the capture, and every step that started has ended.
"""

from __future__ import annotations

from typing import Any

import pytest
from capturetest_support import FakeBrowser

from basis.capture.browser import BrowserCrashed
from basis.capture.runner import Done, Failed, Waiting
from basis.errors.codes import E

from .test_runner import EXPECTED, SIGNALS, Rig


def ended(rig: Rig) -> list[tuple[Any, ...]]:
    starts = {f["detail"]["step_id"] for e, f in rig.store.steps if e == "capture.step_started"}
    out = []
    for event, fields in rig.store.steps:
        d = fields["detail"]
        assert d["capture_id"] == str(rig.capture.id)
        assert fields["entity_type"] == "property_capture" and fields["entity_id"] == rig.capture.id
        if event == "capture.step_ended":
            assert d["step_id"] in starts
            out.append((d["step"], d.get("label"), d["outcome"], fields["code"]))
    assert len(out) == len(starts), "a step started and never ended"
    return out


async def test_the_ordinary_path_is_a_locate_step_and_a_step_per_view() -> None:
    rig = Rig()
    assert await rig.run() == Done(6)
    assert ended(rig) == [
        ("pin check", None, "ok", None),
        ("locate", None, "ok", None),
        *[
            ("view", label, "ok", None)
            for label in (
                "aerial-close",
                "aerial-wide",
                "side-south",
                "side-west",
                "side-north",
                "side-east",
            )
        ],
    ]
    by_name = {f["detail"]["step"]: f for e, f in rig.store.steps if e == "capture.step_ended"}
    assert (
        by_name["pin check"]["detail"]["parent_step_id"] == by_name["locate"]["detail"]["step_id"]
    )
    # The steps are the capture's only new rows; its own events are as they were.
    assert [e["event_type"] for e in rig.store.events] == [
        "capture.started",
        "property.pin_placed",
        "capture.completed",
    ]


async def test_a_blank_render_ends_its_view_failed_with_the_code() -> None:
    rig = Rig(FakeBrowser(blank_moves={1}))
    assert await rig.run() == Failed(E.CAPTURE_BLANK_RENDER)
    assert ended(rig)[-1] == ("view", "aerial-wide", "failed", E.CAPTURE_BLANK_RENDER)


async def test_a_timeout_ends_the_locate_step_as_an_error() -> None:
    rig = Rig(FakeBrowser(on_load={0: TimeoutError("load")}))
    assert await rig.run() == Failed(E.CAPTURE_TIMEOUT)
    assert ended(rig) == [("locate", None, "error", E.CAPTURE_TIMEOUT)]
    [end] = [f for e, f in rig.store.steps if e == "capture.step_ended"]
    assert end["detail"]["error"] == "TimeoutError"  # the message only on the log line


async def test_a_browser_crash_ends_the_view_it_happened_in() -> None:
    rig = Rig(FakeBrowser(on_move={3: BrowserCrashed("closed")}))
    assert await rig.run() == Failed(E.CAPTURE_BROWSER_CRASH)
    assert ended(rig)[-1] == ("view", "side-west", "error", E.CAPTURE_BROWSER_CRASH)


@pytest.mark.parametrize("name", sorted(SIGNALS))
async def test_a_block_signal_pauses_the_step_it_happened_in(name: str) -> None:
    code = EXPECTED.get(name, name)
    rig = Rig(FakeBrowser(on_load={0: SIGNALS[name]}))
    outcome = await rig.run()
    assert isinstance(outcome, Waiting)
    assert ended(rig) == [("locate", None, "paused", code)]


async def test_an_ended_capture_writes_no_step() -> None:
    rig = Rig()
    await rig.run()
    before = len(rig.store.steps)
    assert await rig.run(FakeBrowser()) == Done(6)
    assert len(rig.store.steps) == before
