"""Replay safety: recorded histories must replay against the current workflow code.

BUILD_PLAN 6.3 ``test_versioning`` and 13.1: ``Replayer`` over the histories in
``tests/lifecycle/histories/`` catches a nondeterministic change before it reaches a
running study. Any change to the workflow's command sequence must be guarded with
``workflow.patched`` (see the StudyWorkflow docstring) so these keep replaying.

Re-record the histories (only when the change is deliberately incompatible and no study
started on the old code is still open) with::

    BASIS_RECORD_HISTORIES=1 uv run pytest tests/lifecycle/test_versioning.py -k record

``happy_path``, ``appraisal_reject`` and ``cancelled`` (before any patch) and
``single_rooms_gate`` (recorded by the code at 2728042, every patch before
``components-gate-v1``: a rooms rejection with a flagged photo) are the single rooms review
and must not be re-recorded while such an execution may be open (``-k record`` would
re-record them with the current code); ``components_gate`` (v0.12) is the new flow,
recorded alone with ``-k "record_histories and components_gate"``; ``measure_drafts``
(patch ``measure-drafts-v1``, EVAL_REPORT 110) alone with
``-k "record_histories and measure_drafts"``; ``request_origin`` (patch ``request-origin-v1``,
EVAL_REPORT 166: a start, each decision and a cancellation that name their API request)
alone with ``-k "record_histories and request_origin"``. The replayer has the worker's
interceptor, as the worker does (each scheduled activity gets the origin header).

Histories hold synthetic data only (random ids, ``kitchen_1.jpg``-style file names).

The two scenarios that cancel do it at a quiet gate (``Harness.wait_settled``): the SDK's test
server refuses a cancellation whose activity finished meanwhile, and the execution then never
ends (``test_a_cancelling_scenario_cancels_with_nothing_in_flight`` makes the collision certain).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from lifecycle_support import Harness, Started, open_tasks
from reordered_workflow import ReorderedStudyWorkflow
from sqlalchemy import select
from temporalio import activity
from temporalio.client import WorkflowFailureError, WorkflowHandle, WorkflowHistory
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import (
    Interceptor,
    Replayer,
    StartActivityInput,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)
from temporalio.workflow import NondeterminismError

from basis.activities.analyze_photo import AnalyzePhoto
from basis.activities.transition import Transition
from basis.db.models import Component, Room
from basis.db.session import session_scope
from basis.temporal.service import TemporalWorkflowService
from basis.worker.interceptors import LoggingInterceptor
from basis.workflow.contracts import (
    AnalyzePhotoInput,
    AnalyzePhotoOutput,
    CorrectionInput,
    TransitionInput,
)
from basis.workflow.origin import HEADER, Origin
from basis.workflow.study_workflow import (
    COMPONENTS_GATE_PATCH,
    MEASURE_DRAFTS_PATCH,
    ORIGIN_PATCH,
    StudyWorkflow,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio(loop_scope="session")]

HISTORIES = Path(__file__).parent / "histories"
RECORD_ENV = "BASIS_RECORD_HISTORIES"


def replayer(*workflows: type[Any]) -> Replayer:
    return Replayer(
        workflows=list(workflows or [StudyWorkflow]),
        data_converter=pydantic_data_converter,
        interceptors=[LoggingInterceptor()],
    )


def load(path: Path) -> WorkflowHistory:
    data = json.loads(path.read_text())
    return WorkflowHistory.from_json(data["workflow_id"], data["history"])


# ---------------------------------------------------------------------------- scenarios


async def happy_path(harness: Harness) -> Started:
    started = await harness.start()
    await harness.approve_all(started.handle)
    await harness.result(started.handle)
    return started


async def appraisal_reject_path(harness: Harness) -> Started:
    started = await harness.start()
    await harness.wait_awaiting(started.handle, "appraisal_review", 1)
    await harness.decide(started.handle, harness.decision("appraisal_review", 1, "reject"))
    await harness.approve_all(started.handle, revision=2)
    await harness.result(started.handle)
    return started


async def cancelled_path(harness: Harness) -> Started:
    started = await harness.start()
    await harness.wait_awaiting(started.handle, "appraisal_review", 1)
    # The photo stage runs behind this gate (patch appraisal-gate-early-v1): cancel once it
    # has ended, so no activity can finish while the cancellation is being handled.
    await harness.wait_settled(started.handle, stage="appraisal_review")
    await started.handle.signal(StudyWorkflow.cancel_study, "recorded cancel")
    await harness.result(started.handle)
    return started


async def single_rooms_gate_path(harness: Harness) -> Started:
    """The single rooms review with every patch before components-gate-v1: a rename and a
    flagged photo, then approvals. The recorded history was made by the code at 2728042
    (its input has no ``components_gate``); afresh it runs with ``components_gate=False``."""
    started = await harness.start(components_gate=False)
    handle, sid = started.handle, started.study_id
    await harness.approve(handle, "appraisal_review")
    await harness.wait_awaiting(handle, "rooms_review", 1)
    async with session_scope(harness.sessionmaker) as session:
        rooms = (
            await session.scalars(select(Room).where(Room.study_id == sid, Room.revision == 1))
        ).all()
    kitchen = next(r for r in rooms if r.name == "Kitchen")
    corrections = [
        CorrectionInput(entity_type="room", entity_id=str(kitchen.id), after={"name": "Galley"}),
        CorrectionInput(entity_type="photo", entity_id=str(started.study.photo_ids[2]), after={}),
    ]
    await harness.decide(
        handle, harness.decision("rooms_review", 1, "reject", corrections=corrections)
    )
    await harness.approve(handle, "rooms_review", 2)
    await harness.approve(handle, "assets_review", 2)
    await harness.result(handle)
    return started


async def components_gate_path(harness: Harness) -> Started:
    """Patch components-gate-v1: a rooms rejection with a move, the room step after the
    approval, a components rejection with a count and a flagged photo, then approvals."""
    started = await harness.start()
    handle, sid = started.handle, started.study_id
    await harness.approve(handle, "appraisal_review")
    await harness.wait_awaiting(handle, "rooms_review", 1)
    async with session_scope(harness.sessionmaker) as session:
        rooms = (
            await session.scalars(select(Room).where(Room.study_id == sid, Room.revision == 1))
        ).all()
    bathroom = next(r for r in rooms if r.name == "Bathroom")
    move = CorrectionInput(
        entity_type="photo_room",
        entity_id=str(started.study.photo_ids[1]),
        after={"room_id": str(bathroom.id)},
    )
    await harness.decide(handle, harness.decision("rooms_review", 1, "reject", corrections=[move]))
    await harness.approve(handle, "rooms_review", 2)
    await harness.wait_awaiting(handle, "components_review", 2)
    async with session_scope(harness.sessionmaker) as session:
        component = (
            await session.scalars(
                select(Component).where(Component.study_id == sid, Component.revision == 2)
            )
        ).first()
    assert component is not None
    corrections = [
        CorrectionInput(entity_type="component", entity_id=str(component.id), after={"count": 2}),
        CorrectionInput(entity_type="photo", entity_id=str(started.study.photo_ids[0]), after={}),
    ]
    await harness.decide(
        handle, harness.decision("components_review", 2, "reject", corrections=corrections)
    )
    await harness.approve(handle, "components_review", 3)
    await harness.approve(handle, "assets_review", 3)
    await harness.result(handle)
    return started


async def measure_drafts_path(harness: Harness) -> Started:
    """Patch measure-drafts-v1 (EVAL_REPORT 110): the input asks for the room measurements, so
    ``measure_rooms`` runs before the first ``process_assets`` (the worker's setting is off
    here: it drafts nothing), then an assets rejection and approvals."""
    started = await harness.start(measure_drafts_interior=True)
    handle = started.handle
    await harness.approve(handle, "appraisal_review")
    await harness.approve(handle, "rooms_review")
    status = await harness.wait_for(
        handle,
        lambda s: s.awaiting in ("components_review", "assets_review"),
        "the gate after the rooms review",
    )
    if status.awaiting == "components_review":
        await harness.approve(handle, "components_review", status.revision)
    await harness.wait_awaiting(handle, "assets_review", status.revision)
    await harness.decide(handle, harness.decision("assets_review", status.revision, "reject"))
    await harness.approve(handle, "assets_review", status.revision + 1)
    await harness.result(handle)
    return started


async def request_origin_path(harness: Harness) -> Started:
    """Patch request-origin-v1 (EVAL_REPORT 166): the start, each decision and the
    cancellation name their API request; the activities carry it in a header."""
    study = await harness.seed()
    owner = str(study.owner_id)
    started = await harness.start(study, request_id="req-start", requested_by=owner)
    handle = started.handle
    for stage in ("appraisal_review", "rooms_review"):
        await harness.wait_awaiting(handle, stage, 1)  # type: ignore[arg-type]
        decision = harness.decision(stage, 1).model_copy(  # type: ignore[arg-type]
            update={"request_id": f"req-{stage}"}
        )
        await harness.decide(handle, decision)
    status = await harness.wait_for(
        handle,
        lambda s: s.awaiting in ("components_review", "assets_review"),
        "the gate after the rooms review",
    )
    assert status.awaiting is not None
    # ``awaiting`` names the gate before its transition has run. Cancelled then, the
    # workflow asks to cancel a transition that finishes meanwhile, which the SDK's test
    # server refuses (ACTIVITY_UNKNOWN; a real server accepts it) and the execution never
    # ends. So: cancel once the history shows the gate open and nothing in flight.
    await harness.wait_settled(handle, stage=status.awaiting)
    service = TemporalWorkflowService(harness.client, task_queue=harness.task_queue)
    await service.cancel(handle.id, "withdrawn", Origin.of("req-cancel", owner))
    with pytest.raises(WorkflowFailureError):
        await harness.result(handle)
    return started


SCENARIOS: dict[str, Callable[[Harness], Awaitable[Started]]] = {
    "happy_path": happy_path,
    "appraisal_reject": appraisal_reject_path,
    "cancelled": cancelled_path,
    "single_rooms_gate": single_rooms_gate_path,
    "components_gate": components_gate_path,
    "measure_drafts": measure_drafts_path,
    "request_origin": request_origin_path,
}


# ---------------------------------------------------------------------------- tests


async def test_recorded_histories_exist() -> None:
    names = sorted(p.stem for p in HISTORIES.glob("*.json"))
    assert names == sorted(SCENARIOS), names


@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_recorded_history_replays(name: str) -> None:
    history = load(HISTORIES / f"{name}.json")
    result = await replayer().replay_workflow(history)
    assert result.replay_failure is None


@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_fresh_history_records_and_replays(harness: Harness, name: str) -> None:
    async with harness.worker():
        started = await SCENARIOS[name](harness)
    history = await started.handle.fetch_history()
    restored = WorkflowHistory.from_json(history.workflow_id, history.to_json())
    await replayer().replay_workflow(restored)


# What each cancelling scenario could collide with: the review it cancels at, and the
# activity that may still be open when the status names that review.
CANCELS_AT: dict[str, tuple[str, str]] = {
    "cancelled": ("appraisal_review", "analyze_photo:"),
    "request_origin": ("components_review", "transition:components_review:"),
}


@pytest.mark.parametrize("name", sorted(CANCELS_AT))
async def test_a_cancelling_scenario_cancels_with_nothing_in_flight(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The collision made certain, and the scenario's wait shown to avoid it. The work a
    cancellation could collide with (the photos behind the appraisal review for
    ``cancelled``, the review's own transition for ``request_origin``) is held until the
    scenario waits for the history. At that moment the status already names the review, which
    is all the ``request_origin`` scenario used to wait for, and the held work is open. The
    wait lets it finish, so the cancellation has no activity to cancel; a scenario that did not
    wait would leave it held and cancel it."""
    gate, colliding = CANCELS_AT[name]
    release = asyncio.Event()
    transition, photo = Transition(harness.deps), AnalyzePhoto(harness.deps)

    async def hold() -> None:
        while not release.is_set():
            activity.heartbeat("held")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(release.wait(), 1.0)

    @activity.defn(name="transition")
    async def held_transition(input: TransitionInput) -> None:
        if name == "request_origin" and input.to_stage == gate:
            await hold()
        await transition.run(input)

    @activity.defn(name="analyze_photo")
    async def held_photo(input: AnalyzePhotoInput) -> AnalyzePhotoOutput:
        if name == "cancelled":
            await hold()
        return await photo.run(input)

    seen: list[tuple[str | None, set[str]]] = []
    wait_settled = harness.wait_settled

    async def releasing(handle: WorkflowHandle[Any, Any], **kwargs: Any) -> int:
        status = await harness.status(handle)
        seen.append((status.awaiting, open_tasks((await handle.fetch_history()).events)))
        release.set()
        return await wait_settled(handle, **kwargs)

    monkeypatch.setattr(harness, "wait_settled", releasing)
    try:
        async with harness.worker(transition=held_transition, analyze_photo=held_photo):
            started = await SCENARIOS[name](harness)
    finally:
        release.set()
    assert len(seen) == 1, "the scenario cancelled without waiting for the history"
    [(awaiting, in_flight)] = seen
    assert awaiting == gate
    assert any(activity_id.startswith(colliding) for activity_id in in_flight), in_flight
    history = await started.handle.fetch_history()
    assert not any(
        e.HasField("activity_task_cancel_requested_event_attributes") for e in history.events
    )


def patch_markers(history: WorkflowHistory) -> list[str]:
    """The patch ids recorded in a history (``workflow.patched`` markers)."""
    found = []
    for event in history.events:
        if event.HasField("marker_recorded_event_attributes"):
            details = event.marker_recorded_event_attributes.details
            if "patch-data" in details:
                data = json.loads(details["patch-data"].payloads[0].data)
                found.append(data["id"])
    return found


async def test_the_recorded_histories_span_both_flows() -> None:
    """The histories recorded before patch components-gate-v1 (the single rooms review)
    have no marker of it and replay as such: three before any patch, and single_rooms_gate
    with every earlier patch (an execution open when the patch is deployed). The
    components_gate history has it."""
    for name in ("happy_path", "appraisal_reject", "cancelled"):
        assert patch_markers(load(HISTORIES / f"{name}.json")) == []
    single = patch_markers(load(HISTORIES / "single_rooms_gate.json"))
    assert COMPONENTS_GATE_PATCH not in single
    assert {
        "localize-photos-v1",
        "reconcile-rooms-v1",
        "stage-failure-retry-v1",
        "appraisal-gate-early-v1",
        "provider-account-stop-v1",
        "localize-background-v1",
    } == set(single)
    assert COMPONENTS_GATE_PATCH in patch_markers(load(HISTORIES / "components_gate.json"))
    # Patch measure-drafts-v1 is recorded only by an execution whose input asked for it; the
    # histories recorded before it have no marker and replay without the step.
    for name in ("happy_path", "appraisal_reject", "cancelled", "single_rooms_gate"):
        assert MEASURE_DRAFTS_PATCH not in patch_markers(load(HISTORIES / f"{name}.json"))
    assert MEASURE_DRAFTS_PATCH not in patch_markers(load(HISTORIES / "components_gate.json"))
    assert MEASURE_DRAFTS_PATCH in patch_markers(load(HISTORIES / "measure_drafts.json"))
    # Patch request-origin-v1: every history recorded before it replays without the origin
    # (no marker, no header); the one recorded with it has both.
    for name in sorted(set(SCENARIOS) - {"request_origin"}):
        assert ORIGIN_PATCH not in patch_markers(load(HISTORIES / f"{name}.json")), name
    origin = load(HISTORIES / "request_origin.json")
    assert ORIGIN_PATCH in patch_markers(origin)
    scheduled = [
        e.activity_task_scheduled_event_attributes
        for e in origin.events
        if e.HasField("activity_task_scheduled_event_attributes")
    ]
    assert scheduled and all("basis-origin" in a.header.fields for a in scheduled)


# What each replayed execution schedules: (activity, whether it carries the origin header).
_SCHEDULED: list[tuple[str, bool]] = []


class _HeaderSeen(WorkflowOutboundInterceptor):
    def start_activity(self, input: StartActivityInput) -> Any:
        _SCHEDULED.append((input.activity, HEADER in input.headers))
        return super().start_activity(input)


class _SeeHeaders(WorkflowInboundInterceptor):
    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        super().init(_HeaderSeen(outbound))


class _HeaderWatch(Interceptor):
    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor]:
        return _SeeHeaders


@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_an_execution_recorded_before_the_patch_claims_no_origin(name: str) -> None:
    """Patch request-origin-v1 guards what the activities are told, not the commands: an
    execution open when the patch is deployed carries no origin (its rows read as missing,
    not as ``system``, which would be a false claim), one recorded with it carries one on
    every activity."""
    _SCHEDULED.clear()
    watching = Replayer(
        workflows=[StudyWorkflow],
        data_converter=pydantic_data_converter,
        interceptors=[_HeaderWatch(), LoggingInterceptor()],
    )
    result = await watching.replay_workflow(load(HISTORIES / f"{name}.json"))
    assert result.replay_failure is None
    assert _SCHEDULED, name
    carried = {seen for _, seen in _SCHEDULED}
    assert carried == ({True} if name == "request_origin" else {False}), _SCHEDULED


async def test_replay_detects_an_unguarded_change() -> None:
    history = load(HISTORIES / "happy_path.json")
    with pytest.raises(NondeterminismError):
        await replayer(ReorderedStudyWorkflow).replay_workflow(history)


@pytest.mark.skipif(not os.environ.get(RECORD_ENV), reason=f"set {RECORD_ENV}=1 to re-record")
@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_record_histories(harness: Harness, name: str) -> None:
    async with harness.worker():
        started = await SCENARIOS[name](harness)
    history = await started.handle.fetch_history()
    HISTORIES.mkdir(exist_ok=True)
    events = json.loads(history.to_json())
    _scrub_identity(events)
    document = {"workflow_id": history.workflow_id, "history": events}
    (HISTORIES / f"{name}.json").write_text(json.dumps(document, indent=1, sort_keys=True) + "\n")


def _scrub_identity(value: Any) -> None:
    """Replace worker/client identities (``<pid>@<hostname>``) with a fixed placeholder."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "identity" and isinstance(item, str):
                value[key] = "recorder"
            else:
                _scrub_identity(item)
    elif isinstance(value, list):
        for item in value:
            _scrub_identity(item)
