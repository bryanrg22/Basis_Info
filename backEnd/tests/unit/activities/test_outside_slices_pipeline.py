"""A count that comes from an outside room read in several slices says so on its row
(EVAL_REPORT 121).

The room step keeps, for a room of more photographs than one call takes, the largest
slice's count of each label. Outside, the slices are different walls of the building, so
the count can be low by a wall. The room step writes ``outside_slices:<n>`` on the room;
``process_assets`` puts the same reason, with its code, on every counted row of that room
that carries a count of its own, and on nothing else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from lifecycletest_support import SeededStudy

from basis.activities import Deps
from basis.activities.process_assets import ProcessAssets
from basis.db.repositories.room import RoomRepository
from basis.db.session import session_scope
from basis.domain import counted_items as ci
from basis.errors.catalogue import codes_for_reasons
from basis.errors.codes import E

from .conftest import Env
from .test_counted_items_pipeline import Counted
from .test_process_assets import MEASURED_FIELDS, process, seed_extraction
from .test_process_assets import analyzed as analyzed  # noqa: F401 - the fixture
from .test_site_items_pipeline import Row, of

pytestmark = pytest.mark.integration

SLICED = "outside_slices:2"
# Photo group -> (room type, the room's review reason, label -> count).
PROPERTY: dict[str, tuple[str, str | None, dict[str, int]]] = {
    # The joined outside group, read in two slices; a dropped object in one of them.
    "Outside": (
        "exterior",
        f"dropped_objects:1; {SLICED}",
        {"window": 9, "outdoor_lighting": 4, "garage_door": 1, "siding": 1},
    ),
    # An outside group read in one call.
    "Shed": ("exterior", None, {"window": 1, "outdoor_lighting": 1}),
    # Inside: more windows than the low outside reading, and the garage door again.
    "Bed": ("bedroom", None, {"window": 6}),
    "Hall": ("hallway", None, {"window": 5}),
    "Garage": ("garage", None, {"garage_door": 1}),
}


class Sliced(Counted):
    async def sliced(self) -> dict[str, Row]:
        await seed_extraction(self.base, self.seeded, MEASURED_FIELDS)
        async with session_scope(self.base.sessionmaker) as session:
            repo = RoomRepository(session)
            for name, (room_type, reason, labels) in PROPERTY.items():
                room, _ = await repo.get_or_create(
                    study_id=self.seeded.study_id,
                    revision=1,
                    name=name,
                    room_type=room_type,
                    source="stub",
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


def sliced_reasons(row: Row) -> list[str]:
    return [r for r in reasons(row) if r.startswith(f"{ci.SLICES_REASON}:")]


@pytest.fixture
def site(deps: Deps, seeded: SeededStudy, activity_env: Env, tmp_path: Path) -> Any:
    def build(**settings: Any) -> Sliced:
        return Sliced(deps, seeded, activity_env, tmp_path, **settings)

    return build


async def test_a_counted_row_of_a_room_read_in_slices_says_its_count_may_be_low(
    site: Any, analyzed: Any
) -> None:
    rows = await site(counted_items="per_group").sliced()
    # Every counted row of the sliced room carries the reason, once, and it has its code.
    for label in ("window", "outdoor_lighting", "garage_door"):
        row = of(rows, label)["Outside"]
        assert sliced_reasons(row) == [SLICED], label
        assert row[0].needs_review
        assert E.CHECK_OUTSIDE_ROOM_IN_SLICES in codes_for_reasons(reasons(row))
    # The room's other reason is the room's (the rooms review shows the room flagged); it
    # is not copied onto the rows.
    assert not any(r.startswith("dropped_objects") for r in reasons(of(rows, "window")["Outside"]))
    # A row that is measured, not counted, says nothing: its quantity is not a slice's count.
    assert sliced_reasons(of(rows, "siding")["Outside"]) == []
    # Rows of rooms read in one call, outside or inside, say nothing.
    for label, group in (
        ("window", "Shed"),
        ("outdoor_lighting", "Shed"),
        ("window", "Bed"),
        ("window", "Hall"),
        ("garage_door", "Garage"),
    ):
        assert sliced_reasons(of(rows, label)[group]) == [], (label, group)
    # The count is not changed by the flag.
    assert of(rows, "window")["Outside"][1].quantity == 9


async def test_a_row_that_is_another_rows_item_carries_no_count_and_no_reason(
    site: Any, analyzed: Any
) -> None:
    """Under ``COUNTED_ITEMS=once`` the windows are counted from inside here (11 against 10
    outside): the sliced room's window row is folded and says nothing; had the outside
    reading not been low it would have carried the count. Its lights are no opening, keep
    their own count and keep the reason."""
    rows = await site(counted_items="once").sliced()
    windows = of(rows, "window")
    carrier = [g for g, (_, takeoff, _) in windows.items() if takeoff.quantity > 0]
    assert carrier == ["Bed"] and windows["Bed"][1].quantity == 11
    assert windows["Outside"][1].quantity == 0 and sliced_reasons(windows["Outside"]) == []
    assert sliced_reasons(windows["Bed"]) == []
    assert sliced_reasons(of(rows, "outdoor_lighting")["Outside"]) == [SLICED]
    # The garage door is on a tie, counted outside: its carrier is the sliced room's row.
    doors = of(rows, "garage_door")
    assert doors["Outside"][1].quantity == 1 and sliced_reasons(doors["Outside"]) == [SLICED]
    assert doors["Garage"][1].quantity == 0 and sliced_reasons(doors["Garage"]) == []
