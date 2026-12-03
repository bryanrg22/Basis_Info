"""A count that rests on an outside room read in several slices says so (EVAL_REPORT 121).

The room step keeps, for a room of more photographs than one call takes, the largest slice's
count of each label. Outside, the slices are different walls of the building, so the count
can be low by a wall. The room step writes ``outside_slices:<n>`` on the room; at the assets
review (``process_assets._slices``):

* a counted row of that room that holds a count of its own carries the same reason, with its
  code, and its takeoff record ``outside_slices`` names the room's rows, groups and sides;
* the row that carries an opening's count (section 123) carries it when ANY row of the opening
  came from such a room: its own, a row folded into it, a row standing apart from it. The
  sides were compared to choose the count, so it concerns the carrying row whichever side won;
* a row folded into another (it holds no count) and a measured row say nothing;
* an engineer's count answers it: on the row, or on the carrying row for the property. The
  record stays (``answered_by``), the reason goes, and a reset brings it back. A sliced row
  whose own count the engineer typed no longer weighs on its carrying row.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy, _document

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.enums import DocumentKind
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import counted_items as ci
from basis.errors.catalogue import codes_for_reasons
from basis.errors.codes import E

from .conftest import Env
from .test_counted_items_pipeline import DECISIONS, Counted
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture
from .test_site_items_pipeline import Row, asset_correction, carriers, of, typed

pytestmark = pytest.mark.integration

SLICED = "outside_slices:2"
Groups = dict[str, tuple[str, str | None, dict[str, int]]]
# Photo group -> (room type, the room's review reason, label -> count). The joined outside
# group was read in two slices (and dropped an object in one of them); the shed in one call.
LOSING: Groups = {
    "Outside": (
        "exterior",
        f"dropped_objects:1; {SLICED}",
        {"window": 9, "outdoor_lighting": 4, "garage_door": 1, "siding": 1},
    ),
    "Shed": ("exterior", None, {"window": 1, "outdoor_lighting": 1}),
    # Inside counts more than the low outside reading: 11 against 10.
    "Bed": ("bedroom", None, {"window": 6}),
    "Hall": ("hallway", None, {"window": 5}),
    "Garage": ("garage", None, {"garage_door": 1}),
}
# The same, inside counting fewer (7 against 10): the outside side, the sliced room's, wins.
WINNING: Groups = {
    **LOSING,
    "Bed": ("bedroom", None, {"window": 4}),
    "Hall": ("hallway", None, {"window": 3}),
}
# Outside wins and its carrying row is the shed's, which was read in one call; the sliced
# room's row is folded into it.
FOLDED: Groups = {
    **WINNING,
    "Shed": ("exterior", None, {"window": 12, "outdoor_lighting": 1}),
}


class Sliced(Counted):
    async def sliced(self, groups: Groups) -> dict[str, Row]:
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        async with session_scope(self.base.sessionmaker) as session:
            repo = RoomRepository(session)
            for name, (room_type, reason, labels) in groups.items():
                room, _ = await repo.get_or_create(
                    study_id=self.seeded.study_id,
                    revision=1,
                    name=name,
                    room_type=room_type,
                    source="stub",
                )
                # A photograph of its own, so that a rejection copies the room.
                photo, _ = await _document(
                    session,
                    self.seeded.study_id,
                    self.seeded.owner_id,
                    DocumentKind.PHOTO,
                    f"{name}.jpg",
                )
                await repo.assign_photo(
                    study_id=self.seeded.study_id, document_id=photo, room_id=room.id, revision=1
                )
                for label, count in labels.items():
                    await repo.add_component(
                        study_id=self.seeded.study_id,
                        revision=1,
                        document_id=None,
                        room_id=room.id,
                        label=label,
                        material=None,
                        attachment=None,
                        confidence=0.9,
                        # What reconcile_rooms writes on every row of a room.
                        raw={
                            "source": "vision",
                            "count": count,
                            "group": name,
                            "room_needs_review": reason is not None,
                            "room_review_reason": reason,
                        },
                    )
        await self.env.run(ProcessAssets(self.deps).run, process(self.seeded))
        return await self.rows()


def reasons(row: Row) -> list[str]:
    return [r for r in (row[0].review_reason or "").split("; ") if r]


def sliced(row: Row) -> list[str]:
    return [r for r in reasons(row) if r.startswith(f"{ci.SLICES_REASON}:")]


def record(row: Row) -> dict[str, Any] | None:
    value = row[1].inputs.get(ci.SLICES_INPUT)
    assert value is None or isinstance(value, dict)
    return value


def groups_of(row: Row) -> list[str]:
    found = record(row)
    assert found is not None
    return sorted(str(r["group"]) for r in found["rows"])


@pytest.fixture
def site(deps: Deps, analyzed: SeededStudy, activity_env: Env, tmp_path: Path) -> Any:  # noqa: F811
    def build(**settings: Any) -> Sliced:
        return Sliced(deps, analyzed, activity_env, tmp_path, **settings)

    return build


async def test_every_counted_row_of_a_sliced_room_says_its_count_may_be_low(site: Any) -> None:
    """``per_group``: nothing folds, every row stands on its room's count."""
    rows = await site(counted_items="per_group").sliced(LOSING)
    for label in ("window", "outdoor_lighting", "garage_door"):
        row = of(rows, label)["Outside"]
        assert sliced(row) == [SLICED], label
        assert row[0].needs_review
        assert E.CHECK_OUTSIDE_ROOM_IN_SLICES in codes_for_reasons(reasons(row))
        found = record(row)
        assert found is not None and found["answered_by"] is None
        assert found["sides"] == ["outside"] and groups_of(row) == ["Outside"]
    # The room's other reason is the room's; it is not copied onto rows.
    assert not any(r.startswith("dropped_objects") for r in reasons(of(rows, "window")["Outside"]))
    # A measured row and rows of rooms read in one call, outside or inside, say nothing.
    assert (
        sliced(of(rows, "siding")["Outside"]) == []
        and record(of(rows, "siding")["Outside"]) is None
    )
    for label, group in (("window", "Shed"), ("window", "Bed"), ("garage_door", "Garage")):
        assert sliced(of(rows, label)[group]) == [], (label, group)
        assert record(of(rows, label)[group]) is None
    # The flag does not change the count.
    assert of(rows, "window")["Outside"][1].quantity == 9


async def test_the_sliced_side_losing_still_flags_the_row_that_carries_the_count(
    site: Any,
) -> None:
    """Inside counts 11, the outside reading 10 (the sliced room's 9 and the shed's 1): inside
    is counted and the outside rows fold. The comparison that chose 11 had a side that may be
    low, so the carrying row says so and its record names the sliced room, outside."""
    rows = await site(counted_items="once").sliced(LOSING)
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Bed"] and windows["Bed"][1].quantity == 11
    assert sliced(windows["Bed"]) == [SLICED]
    assert record(windows["Bed"]) == {
        "rows": [
            {
                "component": str(windows["Outside"][0].component_id),
                "reason": SLICED,
                "group": "Outside",
                "side": "outside",
                "answered": False,
            }
        ],
        "sides": ["outside"],
        "reasons": [SLICED],
        "answered_by": None,
    }
    # The folded rows hold no count and say nothing of it.
    for group in ("Outside", "Shed", "Hall"):
        assert windows[group][1].quantity == 0
        assert sliced(windows[group]) == [] and record(windows[group]) is None, group
    # Lights are no opening: the sliced room's row keeps its own count and the reason.
    assert sliced(of(rows, "outdoor_lighting")["Outside"]) == [SLICED]
    # The garage door ties (1 and 1) and is counted outside, on the sliced room's row.
    doors = of(rows, "garage_door")
    assert doors["Outside"][1].quantity == 1 and sliced(doors["Outside"]) == [SLICED]
    assert doors["Garage"][1].quantity == 0 and sliced(doors["Garage"]) == []


async def test_the_sliced_side_winning_flags_the_carrying_row_whether_or_not_it_is_sliced(
    site: Any,
) -> None:
    # The sliced room's row carries: its own count may be low.
    rows = await site(counted_items="once").sliced(WINNING)
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Outside"] and windows["Outside"][1].quantity == 10
    assert sliced(windows["Outside"]) == [SLICED] and groups_of(windows["Outside"]) == ["Outside"]
    for group in ("Shed", "Bed", "Hall"):
        assert sliced(windows[group]) == [], group


async def test_a_sliced_row_folded_into_an_unsliced_carrying_row_flags_that_row(
    site: Any,
) -> None:
    """The shed's row (read in one call) carries the outside count, 21; the sliced room's 9 is
    in that sum and folded into it."""
    rows = await site(counted_items="once").sliced(FOLDED)
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Shed"] and windows["Shed"][1].quantity == 21
    assert sliced(windows["Shed"]) == [SLICED] and groups_of(windows["Shed"]) == ["Outside"]
    assert sliced(windows["Outside"]) == [] and windows["Outside"][1].quantity == 0


@pytest.mark.parametrize("decision", ["a unit price", "a class"])
async def test_a_row_apart_from_a_sliced_room_and_its_carrying_row_both_say_so(
    site: Any, decision: str
) -> None:
    """The engineer decides something about the sliced room's window row that is not its
    count: it stands apart on the slice's count, which may be low, and the carrying row that
    holds the rest rests on it too."""
    built = site(counted_items="once")
    rows = await built.sliced(LOSING)
    rows = await built.correct(
        asset_correction(of(rows, "window")["Outside"], DECISIONS[decision], "the outside's")
    )
    for _ in range(2):
        windows = of(rows, "window")
        assert carriers(rows, "window") == ["Bed", "Outside"], f"revision {built.revision}"
        assert windows["Outside"][1].quantity == 9
        assert sliced(windows["Outside"]) == [SLICED]
        assert sliced(windows["Bed"]) == [SLICED] and groups_of(windows["Bed"]) == ["Outside"]
        rows = await built.correct()


async def test_an_engineers_count_on_a_sliced_row_answers_the_flag_and_a_reset_restores_it(
    site: Any,
) -> None:
    built = site(counted_items="once")
    rows = await built.sliced(LOSING)
    # Lights (no opening): the engineer counts the sliced room's lights.
    rows = await built.correct(
        asset_correction(of(rows, "outdoor_lighting")["Outside"], typed(9, "EA"))
    )
    lights = of(rows, "outdoor_lighting")["Outside"]
    assert lights[1].quantity == 9 and sliced(lights) == []
    found = record(lights)
    assert found is not None and found["answered_by"] == "engineer" and found["reasons"] == []
    assert found["rows"][0]["answered"] is True
    rows = await built.correct(asset_correction(lights, {"reset": True}))
    lights = of(rows, "outdoor_lighting")["Outside"]
    assert lights[1].quantity == 4 and sliced(lights) == [SLICED]
    assert record(lights) is not None and record(lights)["answered_by"] is None  # type: ignore[index]


async def test_an_engineers_count_on_a_sliced_window_row_stands_apart_and_frees_the_carrier(
    site: Any,
) -> None:
    """Typed on the sliced room's window row, the count is the engineer's: that row stands
    apart and says nothing, and the carrying row no longer rests on a slice. A reset brings
    both back."""
    built = site(counted_items="once")
    rows = await built.sliced(LOSING)
    rows = await built.correct(asset_correction(of(rows, "window")["Outside"], typed(14, "EA")))
    windows = of(rows, "window")
    # 14 + 1 outside now counts more than 11 inside: the property's count is 15.
    assert windows["Outside"][1].quantity == 14 and sliced(windows["Outside"]) == []
    carrier = next(g for g in carriers(rows, "window") if g != "Outside")
    assert sliced(windows[carrier]) == []
    answered = record(windows[carrier])
    assert answered is not None and answered["answered_by"] == "engineer"
    rows = await built.correct(asset_correction(windows["Outside"], {"reset": True}))
    windows = of(rows, "window")
    assert carriers(rows, "window") == ["Bed"] and sliced(windows["Bed"]) == [SLICED]


async def test_the_engineers_count_on_the_carrying_row_answers_the_flag_until_reset(
    site: Any,
) -> None:
    built = site(counted_items="once")
    rows = await built.sliced(LOSING)
    rows = await built.correct(asset_correction(of(rows, "window")["Bed"], typed(30, "EA")))
    for _ in range(2):
        bed = of(rows, "window")["Bed"]
        assert bed[1].quantity == 30 and sliced(bed) == []
        found = record(bed)
        assert found is not None and found["answered_by"] == "engineer"
        assert found["reasons"] == [SLICED]  # the record keeps what it answered
        rows = await built.correct()
    rows = await built.correct(asset_correction(of(rows, "window")["Bed"], {"reset": True}))
    bed = of(rows, "window")["Bed"]
    assert bed[1].quantity == 11 and sliced(bed) == [SLICED]
