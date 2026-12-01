"""``measure_rooms``: each measured room drafted from its photos (EVAL_REPORT 110).

On the seeded study (a Kitchen of two photos, a Bathroom of one) with a scripted model: one call
per room at the production settings section 107 chose (claude-sonnet-5-5, low effort, 1,200
tokens, ``measure_interior_reference/v1``, the photos at high detail), each paid call in
``llm_calls`` about its room; an unusable answer asked once more then ``failed``; refused photos
``refused`` with no retry; a transient provider error ``failed`` (never a number); the budget
checked before the first call; an account error stops the step; the setting off, no room of a
measured type, and a completed key make no call.
"""

from __future__ import annotations

from typing import Any

import pytest
from lifecycletest_support import SeededStudy, make_deps
from sqlalchemy import func, select
from temporalio.exceptions import ApplicationError

from basis.activities import Deps
from basis.activities.measure_rooms import MeasureRooms
from basis.db.models import LlmCall, Room
from basis.db.session import session_scope
from basis.errors.codes import E
from basis.llm import ScriptedTurn, Usage
from basis.llm.errors import (
    ProviderAccountError,
    ProviderBadResponse,
    ProviderRequestRejected,
    ProviderUnavailable,
)
from basis.llm.provider import ScriptedProvider
from basis.vision.measure_interior import InteriorAnswer
from basis.workflow.contracts import MeasureRoomsInput

from .conftest import Env
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture

pytestmark = pytest.mark.integration

USAGE = Usage(input_tokens=3200, output_tokens=220)


def answer(**over: Any) -> InteriorAnswer:
    values: dict[str, Any] = {
        "length_ft": 15.0,
        "width_ft": 12.0,
        "floor_area_sf": 180.0,
        "ceiling_height_ft": 8.0,
        "perimeter_ft": 54.0,
        "wall_area_sf": 432.0,
        "countertop_sf": 28.0,
        "cabinet_lf": 16.0,
        "room_fully_seen": False,
        "outline_shape": "rectangle",
        "confidence": "medium",
        "notes": "measured against the 80 in door",
    }
    return InteriorAnswer(**{**values, **over})


def deps_with(
    deps: Deps, turns: list[ScriptedTurn], **settings: Any
) -> tuple[Deps, ScriptedProvider]:
    provider = ScriptedProvider(turns, model="claude-sonnet-5-5")
    changed = deps.settings.model_copy(update={"measure_drafts_interior": True, **settings})
    return make_deps(deps.sessionmaker, deps.storage, changed, llm=provider), provider


def measure(seeded: SeededStudy, budget: float = 1.0, key: str = "k-measure") -> MeasureRoomsInput:
    return MeasureRoomsInput(
        study_id=str(seeded.study_id), revision=1, idempotency_key=key, budget_remaining_usd=budget
    )


async def room_ids(deps: Deps, seeded: SeededStudy) -> dict[str, str]:
    async with session_scope(deps.sessionmaker) as session:
        rows = (await session.scalars(select(Room).where(Room.study_id == seeded.study_id))).all()
    return {r.name: str(r.id) for r in rows}


async def calls(deps: Deps) -> list[LlmCall]:
    async with session_scope(deps.sessionmaker) as session:
        return list((await session.scalars(select(LlmCall))).all())


async def test_each_measured_room_is_one_call_at_the_production_settings(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    turns = [ScriptedTurn(parsed=answer(), usage=USAGE), ScriptedTurn(parsed=answer(), usage=USAGE)]
    measured, provider = deps_with(deps, turns)
    out = await activity_env.run(MeasureRooms(measured).run, measure(analyzed))
    assert (out.rooms, out.drafted, out.not_drafted) == (2, 2, 0)
    ids = await room_ids(deps, analyzed)
    by_room = {d.room_id: d for d in out.drafts}
    kitchen = by_room[ids["Kitchen"]]
    assert kitchen.status == "drafted" and kitchen.room_type == "kitchen"
    assert kitchen.photos == tuple(str(p) for p in analyzed.photo_ids[:2])
    assert kitchen.quantities["countertop_sf"] == 28.0 and kitchen.model == "claude-sonnet-5-5"
    assert kitchen.prompt_version == "measure_interior_reference/v1"
    assert by_room[ids["Bathroom"]].photos == (str(analyzed.photo_ids[2]),)
    for request in provider.requests:
        assert request.model == "claude-sonnet-5-5" and request.reasoning_effort == "low"
        assert request.max_tokens == 1200 and request.response_model is InteriorAnswer
        assert request.prompt_version == "measure_interior_reference/v1"
        assert all(i.detail == "high" for i in request.messages[0].images)
    texts = sorted(r.messages[0].content for r in provider.requests)
    assert texts == [
        "The room is a bathroom. 1 photos of it follow, taken from different spots in the "
        "room. Measure the room.",
        "The room is a kitchen. 2 photos of it follow, taken from different spots in the room. "
        "Measure the room.",
    ]
    ledger = await calls(deps)
    assert len(ledger) == 2 and {c.activity for c in ledger} == {"measure_rooms"}
    assert {str(c.entity_id) for c in ledger} == {ids["Kitchen"], ids["Bathroom"]}
    assert out.cost_usd == pytest.approx(sum(float(c.cost_usd) for c in ledger), abs=1e-6)
    assert out.cost_usd > 0
    # Each room's own calls, though the rooms share one budget in flight.
    assert sum(d.cost_usd for d in out.drafts) == pytest.approx(out.cost_usd, abs=1e-6)
    assert by_room[ids["Kitchen"]].cost_usd == pytest.approx(out.cost_usd / 2, abs=1e-6)


async def test_an_unusable_answer_is_asked_once_more_then_the_room_keeps_todays_rows(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    bad = ProviderBadResponse("no JSON", provider="scripted")
    # Rooms run concurrently; the scripted turns are taken in call order, so both rooms see
    # the same sequence: every call unusable.
    turns = [ScriptedTurn(raise_error=bad) for _ in range(4)]
    measured, provider = deps_with(deps, turns)
    out = await activity_env.run(MeasureRooms(measured).run, measure(analyzed))
    assert len(provider.requests) == 4  # two attempts a room
    assert out.drafted == 0 and out.not_drafted == 2
    assert {d.status for d in out.drafts} == {"failed"}
    assert {d.code for d in out.drafts} == {E.MEASURE_ROOM_NOT_DRAFTED}
    assert all(d.quantities == {} for d in out.drafts)


async def test_refused_photos_are_not_asked_again_and_a_transient_error_is_no_number(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    turns = [
        ScriptedTurn(
            raise_error=ProviderRequestRejected("content filter", provider="scripted", status=400)
        ),
        ScriptedTurn(raise_error=ProviderUnavailable("503", provider="scripted", status=503)),
    ]
    measured, provider = deps_with(deps, turns, photo_concurrency=1)
    out = await activity_env.run(MeasureRooms(measured).run, measure(analyzed))
    assert len(provider.requests) == 2
    assert sorted(d.status for d in out.drafts) == ["failed", "refused"]
    assert all(d.quantities == {} and d.reason for d in out.drafts)


async def test_the_budget_is_checked_before_the_first_call(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    measured, provider = deps_with(deps, [])
    with pytest.raises(ApplicationError) as raised:
        await activity_env.run(MeasureRooms(measured).run, measure(analyzed, budget=0.001))
    assert raised.value.type == "BudgetExceededError" and raised.value.non_retryable
    assert E.MEASURE_INTERIOR_BUDGET in str(raised.value)
    assert provider.requests == []


async def test_an_account_error_stops_the_step(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    turns = [
        ScriptedTurn(raise_error=ProviderAccountError("no credit", provider="scripted", status=402))
    ] * 2
    measured, _ = deps_with(deps, turns)
    with pytest.raises(ApplicationError) as raised:
        await activity_env.run(MeasureRooms(measured).run, measure(analyzed))
    assert raised.value.type == "ProviderAccountError" and raised.value.non_retryable


async def test_off_no_room_or_a_completed_key_makes_no_call(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    off, provider = deps_with(deps, [], measure_drafts_interior=False)
    out = await activity_env.run(MeasureRooms(off).run, measure(analyzed, key="k-off"))
    assert out.drafts == () and provider.requests == []
    turns = [ScriptedTurn(parsed=answer(), usage=USAGE), ScriptedTurn(parsed=answer(), usage=USAGE)]
    on, provider = deps_with(deps, turns)
    first = await activity_env.run(MeasureRooms(on).run, measure(analyzed))
    again = await activity_env.run(MeasureRooms(on).run, measure(analyzed))
    assert again == first and len(provider.requests) == 2
    async with session_scope(deps.sessionmaker) as session:
        await session.execute(
            Room.__table__.update()  # type: ignore[attr-defined]
            .where(Room.study_id == analyzed.study_id)
            .values(room_type="garage")
        )
    out = await activity_env.run(MeasureRooms(on).run, measure(analyzed, key="k-garage"))
    assert out.rooms == 0 and len(provider.requests) == 2
    async with session_scope(deps.sessionmaker) as session:
        assert await session.scalar(select(func.count()).select_from(LlmCall)) == 2


async def test_without_a_provider_the_step_fails_without_retry(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    changed = deps.settings.model_copy(update={"measure_drafts_interior": True})
    no_llm = make_deps(deps.sessionmaker, deps.storage, changed, llm=None)
    with pytest.raises(ApplicationError) as raised:
        await activity_env.run(MeasureRooms(no_llm).run, measure(analyzed))
    assert raised.value.non_retryable


# ------------------------------------------- a room is drafted once per study (EVAL_REPORT 116)
#
# A reopen or a restart is a new execution with a new key. It once asked the model about every
# room again, and the same photos came back with other numbers (live run 8: 5 of 28 unverified
# drafts changed after a reopen, one by 29 %).


def two(kitchen_floor: float, bath_floor: float) -> list[ScriptedTurn]:
    return [
        ScriptedTurn(parsed=answer(floor_area_sf=kitchen_floor), usage=USAGE),
        ScriptedTurn(parsed=answer(floor_area_sf=bath_floor), usage=USAGE),
    ]


def floors(out: Any, ids: dict[str, str]) -> dict[str, float | None]:
    by_room = {d.room_id: d for d in out.drafts}
    return {
        name: by_room[room].quantities.get("floor_area_sf") if room in by_room else None
        for name, room in ids.items()
    }


async def test_a_later_execution_takes_the_rooms_earlier_drafts_without_a_call(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    first_deps, provider = deps_with(deps, two(180.0, 60.0), photo_concurrency=1)
    first = await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    ids = await room_ids(deps, analyzed)
    drafted = floors(first, ids)
    assert sorted(v for v in drafted.values() if v) == [60.0, 180.0] and first.cost_usd > 0
    # The reopen: a new execution, a new key, and a model that would answer differently.
    later_deps, later = deps_with(deps, two(999.0, 999.0), photo_concurrency=1)
    out = await activity_env.run(MeasureRooms(later_deps).run, measure(analyzed, key="run-2"))
    assert later.requests == [] and floors(out, ids) == drafted
    assert (out.rooms, out.drafted, out.not_drafted, out.cost_usd) == (2, 2, 0, 0.0)
    assert all(d.cost_usd == 0.0 for d in out.drafts)
    assert [d.room_id for d in out.drafts] == [d.room_id for d in first.drafts]  # planned order
    assert len(await calls(deps)) == 2  # nothing paid twice
    # Every room carried: no provider is needed at all.
    changed = deps.settings.model_copy(update={"measure_drafts_interior": True})
    no_llm = make_deps(deps.sessionmaker, deps.storage, changed, llm=None)
    out = await activity_env.run(MeasureRooms(no_llm).run, measure(analyzed, key="run-3"))
    assert floors(out, ids) == drafted


async def test_the_rooms_of_a_new_revision_take_the_drafts_by_their_photos(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    from .test_process_assets import start_revision_two

    first_deps, _ = deps_with(deps, two(180.0, 60.0), photo_concurrency=1)
    first = await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    await start_revision_two(deps, analyzed, activity_env)  # new rooms, the same photos
    later_deps, later = deps_with(deps, [], photo_concurrency=1)
    second = MeasureRoomsInput(
        study_id=str(analyzed.study_id),
        revision=2,
        idempotency_key="run-2",
        budget_remaining_usd=1.0,
    )
    out = await activity_env.run(MeasureRooms(later_deps).run, second)
    assert later.requests == [] and out.drafted == 2
    assert {d.room_id for d in out.drafts}.isdisjoint({d.room_id for d in first.drafts})
    by_photos = {d.photos: d.quantities for d in first.drafts}
    assert all(d.quantities == by_photos[d.photos] for d in out.drafts)
    async with session_scope(deps.sessionmaker) as session:
        current = set(
            (
                await session.scalars(
                    select(Room.id).where(Room.study_id == analyzed.study_id, Room.revision == 2)
                )
            ).all()
        )
    assert {d.room_id for d in out.drafts} <= {str(r) for r in current}


async def test_a_room_whose_photos_changed_is_asked_again_and_the_other_is_not(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    from basis.db.models import PhotoRoom

    first_deps, _ = deps_with(deps, two(180.0, 60.0), photo_concurrency=1)
    first = await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    ids = await room_ids(deps, analyzed)
    before = floors(first, ids)
    # The kitchen loses its second photo (moved to another room at the rooms review).
    async with session_scope(deps.sessionmaker) as session:
        await session.execute(
            PhotoRoom.__table__.delete().where(  # type: ignore[attr-defined]
                PhotoRoom.document_id == analyzed.photo_ids[1]
            )
        )
    later_deps, later = deps_with(
        deps, [ScriptedTurn(parsed=answer(floor_area_sf=150.0), usage=USAGE)]
    )
    out = await activity_env.run(MeasureRooms(later_deps).run, measure(analyzed, key="run-2"))
    assert len(later.requests) == 1
    assert "kitchen" in later.requests[0].messages[0].content
    after = floors(out, ids)
    assert after["Kitchen"] == 150.0 and after["Bathroom"] == before["Bathroom"]
    assert out.cost_usd > 0 and len(await calls(deps)) == 3


async def test_a_refused_or_failed_room_is_asked_again(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    turns = [
        ScriptedTurn(parsed=answer(floor_area_sf=180.0), usage=USAGE),
        ScriptedTurn(
            raise_error=ProviderRequestRejected("content filter", provider="scripted", status=400)
        ),
    ]
    first_deps, _ = deps_with(deps, turns, photo_concurrency=1)
    first = await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    assert sorted(d.status for d in first.drafts) == ["drafted", "refused"]
    refused = next(d for d in first.drafts if d.status == "refused")
    later_deps, later = deps_with(
        deps, [ScriptedTurn(parsed=answer(floor_area_sf=55.0), usage=USAGE)]
    )
    out = await activity_env.run(MeasureRooms(later_deps).run, measure(analyzed, key="run-2"))
    assert len(later.requests) == 1 and out.drafted == 2
    again = next(d for d in out.drafts if d.room_id == refused.room_id)
    assert again.status == "drafted" and again.quantities["floor_area_sf"] == 55.0
    kept = next(d for d in out.drafts if d.room_id != refused.room_id)
    assert kept.quantities["floor_area_sf"] == 180.0 and kept.cost_usd == 0.0


async def test_another_model_asks_every_room_again(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    first_deps, _ = deps_with(deps, two(180.0, 60.0), photo_concurrency=1)
    await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    other = ScriptedProvider(two(200.0, 70.0), model="claude-opus-5-5")
    changed = deps.settings.model_copy(
        update={
            "measure_drafts_interior": True,
            "measure_interior_model": "claude-opus-5-5",
            "photo_concurrency": 1,
        }
    )
    later_deps = make_deps(deps.sessionmaker, deps.storage, changed, llm=other)
    out = await activity_env.run(MeasureRooms(later_deps).run, measure(analyzed, key="run-2"))
    assert len(other.requests) == 2
    assert sorted(d.quantities["floor_area_sf"] for d in out.drafts) == [70.0, 200.0]


def test_a_draft_is_carried_only_for_the_same_question() -> None:
    import uuid as uuid_module

    from basis.activities.measure_rooms import PlannedRoom, carried_draft, draft_key
    from basis.workflow.contracts import RoomDraftOut

    photos = (uuid_module.uuid4(), uuid_module.uuid4())
    room = PlannedRoom(uuid_module.uuid4(), "kitchen", photos, ("a", "b"))
    draft = RoomDraftOut(
        room_id="an-earlier-room",
        room_type="kitchen",
        photos=tuple(str(p) for p in photos),
        status="drafted",
        quantities={"floor_area_sf": 180.0},
        model="m",
        prompt_version="p/v1",
        cost_usd=0.012,
    )
    earlier = {draft_key("kitchen", photos): draft}
    carried = carried_draft(room, earlier, "m", "p/v1")
    assert carried is not None and carried.room_id == str(room.room_id)
    assert carried.cost_usd == 0.0 and carried.quantities == draft.quantities
    assert carried_draft(room, earlier, "m", "p/v2") is None  # another prompt
    assert carried_draft(room, earlier, "m2", "p/v1") is None  # another model
    reordered = PlannedRoom(room.room_id, "kitchen", photos[::-1], ("b", "a"))
    assert carried_draft(reordered, earlier, "m", "p/v1") is None  # the photos in another order
    bedroom = PlannedRoom(room.room_id, "bedroom", photos, ("a", "b"))
    assert carried_draft(bedroom, earlier, "m", "p/v1") is None  # another room type
    assert carried_draft(room, {}, "m", "p/v1") is None


async def test_the_latest_earlier_draft_is_the_one_carried_and_off_asks_again(
    deps: Deps, analyzed: SeededStudy, activity_env: Env
) -> None:
    first_deps, _ = deps_with(deps, two(180.0, 60.0), photo_concurrency=1)
    await activity_env.run(MeasureRooms(first_deps).run, measure(analyzed, key="run-1"))
    # MEASURE_DRAFTS_CARRY off: the second execution asks again, as before the setting.
    off_deps, off = deps_with(
        deps, two(200.0, 70.0), photo_concurrency=1, measure_drafts_carry=False
    )
    second = await activity_env.run(MeasureRooms(off_deps).run, measure(analyzed, key="run-2"))
    assert len(off.requests) == 2
    ids = await room_ids(deps, analyzed)
    assert sorted(v for v in floors(second, ids).values() if v) == [70.0, 200.0]
    # On again: the third takes the second's drafts, the latest.
    on_deps, on = deps_with(deps, [], photo_concurrency=1)
    third = await activity_env.run(MeasureRooms(on_deps).run, measure(analyzed, key="run-3"))
    assert on.requests == [] and floors(third, ids) == floors(second, ids)
