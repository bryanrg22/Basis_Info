"""The order that is the same in every revision (EVAL_REPORT 118; ``basis.domain.row_order``).

Pure: the keys, in the order of their rules, and the material of an item several rows share.

* a tie is broken by the photographs a row was seen in, then by what it says (its room, its
  material, attachment and count), then by the root of its lineage, and by its id last;
* two revisions whose rows are the same but for their ids sort the same, whatever the ids;
* the item's material is the rows' majority, an engineer's first, alphabetical on a tie, and
  never a material that says nothing.
"""

from __future__ import annotations

import itertools
import random
import uuid
from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from basis.domain.row_order import (
    LINEAGE,
    ORDERED_AS,
    asset_key,
    component_key,
    item_material,
    lineage_of,
    ordered_as,
    photographs,
    room_key,
)

P1, P2, P3 = (str(uuid.UUID(int=n)) for n in (1, 2, 3))


@dataclass(frozen=True)
class Room:
    name: str = "Kitchen"
    room_type: str = "kitchen"
    floor: str | None = "1"
    id: uuid.UUID = field(default_factory=uuid.uuid4)


@dataclass(frozen=True)
class Row:
    """A component as the key reads it."""

    document_id: uuid.UUID | None = None
    material: str | None = None
    attachment: str | None = None
    raw: Any = None
    id: uuid.UUID = field(default_factory=uuid.uuid4)


def inventory(seen: list[str], photos: list[str], count: int = 1, **fields: Any) -> Row:
    return Row(raw={"seen_in": seen, "photos": photos, "count": count}, **fields)


def copied(row: Row) -> Row:
    """The row as the next revision has it: everything but the id."""
    return replace(row, id=uuid.uuid4())


def test_the_photographs_a_row_was_seen_in() -> None:
    document = uuid.UUID(int=7)
    assert photographs(document, {"seen_in": [P1]}) == (str(document), str(document))
    # In id order, whatever order the lists were written in.
    assert photographs(None, {"seen_in": [P2, P1], "photos": [P3, P1, P2]}) == (
        f"{P1},{P2}",
        f"{P1},{P2},{P3}",
    )
    assert photographs(None, {"source": "room_manual"}) == ("", "")
    assert photographs(None, None) == ("", "") == photographs(None, "not a record")
    assert photographs(None, {"seen_in": "x", "photos": 3}) == ("", "")


def test_the_rules_apply_in_their_order() -> None:
    room = Room()
    front = inventory([P1], [P1, P2])
    # 1. the photographs first: a row seen in an earlier photograph comes first whatever its
    # material, count, lineage or id.
    rear = inventory([P2], [P1, P2], material="aaa", count=0, id=uuid.UUID(int=0))
    assert component_key(front, room, uuid.UUID(int=9)) < component_key(rear, room, None)
    # 2. then what the row says: the room's name, floor and type, its material, attachment,
    # count, each only when everything before it is equal.
    base = inventory([P1], [P1], material="oak", attachment="permanent", count=2)
    later = [
        (replace(base, id=uuid.uuid4()), Room(name="Kitchen 2")),
        (replace(base, id=uuid.uuid4()), Room(floor="2")),
        (replace(base, id=uuid.uuid4()), Room(room_type="kitchenette")),
        (replace(base, material="pine", id=uuid.uuid4()), room),
        (replace(base, attachment="removable", id=uuid.uuid4()), room),
        (inventory([P1], [P1], material="oak", attachment="permanent", count=3), room),
    ]
    for row, where in later:
        assert component_key(base, room) < component_key(row, where)
    # Count is a number: 10 comes after 9.
    nine, ten = inventory([P1], [P1], count=9), inventory([P1], [P1], count=10)
    assert component_key(nine, room) < component_key(ten, room)
    # 3. then the root of the lineage, before the row's own id.
    low, high = uuid.UUID(int=1), uuid.UUID(int=2)
    first = replace(base, id=uuid.UUID(int=99))
    second = replace(base, id=uuid.UUID(int=5))
    assert component_key(first, room, low) < component_key(second, room, high)
    # 4. and the id only when everything else is equal (two rows new in this revision).
    assert component_key(second, room) < component_key(first, room)
    assert component_key(first, room, low) != component_key(second, room, low)
    # A row with no room, and no row at all (a concealed row: one per label).
    assert component_key(base, None)[2:5] == ("", "", "")
    assert component_key(None, room) == ()


def test_material_and_attachment_are_compared_as_written_in_any_case() -> None:
    room = Room()
    one = inventory([P1], [P1], material=" Oak ", attachment="Permanent")
    two = replace(one, material="oak", attachment="permanent")
    assert component_key(one, room)[5:7] == component_key(two, room)[5:7] == ("oak", "permanent")


@pytest.mark.parametrize("seed", range(20))
def test_two_revisions_with_the_same_rows_sort_the_same_whatever_their_ids(seed: int) -> None:
    """The property the report needs: copy every row under a new random id, keep its root,
    and the order by key is the order of the first revision, for any ids."""
    rng = random.Random(seed)
    kitchen, bath = Room(), Room(name="Bath", room_type="bathroom")
    rows = [
        (inventory([P1], [P1, P2], material="paint"), kitchen),
        (inventory([P1], [P1, P2], material="paint"), kitchen),  # equal: only lineage differs
        (inventory([P1], [P1, P2], material="paint"), kitchen),
        (inventory([P2], [P1, P2], material="paint"), kitchen),
        (inventory([P3], [P3], material="tile"), bath),
        (Row(document_id=uuid.UUID(P2), material="vinyl"), kitchen),
        (Row(raw={"source": "room_manual", "count": 1}, material="oak"), kitchen),
        (Row(raw={"source": "room_manual", "count": 1}, material="oak"), bath),
    ]
    roots = {row.id: row.id for row, _ in rows}

    def ordered(revision: list[tuple[Row, Room, uuid.UUID]]) -> list[uuid.UUID]:
        return [root for _, _, root in sorted(revision, key=lambda r: component_key(*r))]

    revision = [(row, room, roots[row.id]) for row, room in rows]
    first = ordered(revision)
    assert len(set(first)) == len(rows)
    for _ in range(4):  # four more revisions, each a copy under new ids, in any order
        revision = [(copied(row), room, root) for row, room, root in revision]
        rng.shuffle(revision)
        assert ordered(revision) == first
    # Ids made to run the other way: by id the rows fall in the opposite order (the defect),
    # by key in the first revision's.
    place = {root: n for n, root in enumerate(first)}
    revision = [
        (replace(row, id=uuid.UUID(int=len(rows) - place[root])), room, root)
        for row, room, root in revision
    ]
    by_id = [root for _, _, root in sorted(revision, key=lambda r: str(r[0].id))]
    assert by_id == list(reversed(first))
    assert ordered(revision) == first


def test_rebuilt_rows_with_the_same_content_sort_the_same_without_a_lineage() -> None:
    """A room rebuilt with the same answer has new ids and no parent (a reopen below the
    components review): rows that differ in what they say still keep their order."""
    room = Room()

    def build() -> list[Row]:
        return [
            inventory([P1], [P1, P2], material="stone", count=1),
            inventory([P1], [P1, P2], material="laminate", count=1),
            inventory([P1], [P1, P2], material="laminate", count=4),
            inventory([P2], [P1, P2], material="stone", count=1),
        ]

    def said(rows: list[Row]) -> list[tuple[Any, ...]]:
        return [
            (r.material, r.raw["count"], r.raw["seen_in"])
            for r in sorted(rows, key=lambda r: component_key(r, room))
        ]

    assert said(build()) == said(build()) == said(list(reversed(build())))


def test_the_asset_key_keeps_the_exports_leading_order_and_puts_the_id_last() -> None:
    room = Room()
    row = inventory([P1], [P1])
    key = asset_key(
        room_name="Kitchen",
        label="window",
        category="Windows",
        component=component_key(row, room),
        asset_id=uuid.UUID(int=4),
    )
    assert key[:3] == ("Kitchen", "window", "Windows")
    assert key[-1] == str(uuid.UUID(int=4)) and len(key) == 3 + 10 + 1
    # A concealed row: no room, no component; its label is its place.
    concealed = asset_key(
        room_name=None, label="foundation", category="Foundation", component=(), asset_id="a"
    )
    assert concealed == ("", "foundation", "Foundation", "a")
    assert asset_key(room_name=None, label=None, category="c", component=(), asset_id="a")[:2] == (
        "",
        "",
    )


def test_rooms_of_one_name_are_told_apart_by_floor_type_and_photographs() -> None:
    assert room_key(None) == ("", "", "", "")
    upper, lower = Room(name="Bedroom", floor="2"), Room(name="Bedroom", floor="1")
    assert room_key(lower) < room_key(upper)
    assert room_key(Room(name="Bedroom", floor=None)) < room_key(lower)
    one, two = Room(name="Bath"), Room(name="Bath")
    assert (
        room_key(one, [P2, P1]) == room_key(two, [P1, P2]) == ("Bath", "1", "kitchen", f"{P1},{P2}")
    )
    assert room_key(one, [P1]) < room_key(two, [P2])


def test_the_lineage_a_takeoff_records() -> None:
    assert lineage_of({LINEAGE: "abc"}) == "abc"
    for nothing in (None, {}, {LINEAGE: ""}, {LINEAGE: None}, {LINEAGE: 3}, "lineage", []):
        assert lineage_of(nothing) is None


def test_a_copy_of_a_row_without_lineage_is_ordered_as_the_asset_it_copies() -> None:
    assert ordered_as({ORDERED_AS: "old-asset"}, "new-asset") == "old-asset"
    for nothing in (None, {}, {ORDERED_AS: ""}, {ORDERED_AS: 7}, "x"):
        assert ordered_as(nothing, "own") == "own"
    assert ordered_as({}, uuid.UUID(int=5)) == str(uuid.UUID(int=5))


def test_the_photographs_may_be_file_names_as_the_room_step_writes_them() -> None:
    """``reconcile_rooms`` records the photographs an object was seen in by file name and the
    room's by document id: both are given once and no revision changes them."""
    row = inventory(["Kitchen photo 2.jpg", "Kitchen photo 1.jpg"], [P2, P1])
    assert photographs(None, row.raw) == (
        "Kitchen photo 1.jpg,Kitchen photo 2.jpg",
        f"{P1},{P2}",
    )
    first = inventory(["Kitchen photo 1.jpg"], [P1, P2])
    second = inventory(["Kitchen photo 2.jpg"], [P1, P2], id=uuid.UUID(int=0))
    assert component_key(first, Room()) < component_key(second, Room())


def test_the_items_material_is_what_most_rows_say() -> None:
    rows = [("metal", False), ("metal", False), ("aluminum", False)]
    assert item_material(rows) == "metal"
    # Whichever row comes first, or carries the quantity: every order gives the same answer.
    assert {item_material(p) for p in itertools.permutations(rows)} == {"metal"}
    assert item_material([("aluminum", False)]) == "aluminum"
    # Compared as written in any case; underscores kept for the rules table's lookup.
    assert item_material(
        [("Asphalt_Shingle ", False), ("asphalt_shingle", False), ("metal", False)]
    ) == ("asphalt_shingle")


def test_a_tie_is_alphabetical_not_the_carrying_rows() -> None:
    rows = [("metal", False), ("aluminum", False)]
    assert {item_material(p) for p in itertools.permutations(rows)} == {"aluminum"}
    four = [("wood", False), ("vinyl", False), ("wood", False), ("vinyl", False)]
    assert {item_material(p) for p in itertools.permutations(four)} == {"vinyl"}


def test_an_engineers_material_comes_before_the_photographs() -> None:
    rows = [("metal", False), ("metal", False), ("slate", True)]
    assert {item_material(p) for p in itertools.permutations(rows)} == {"slate"}
    # Two engineers' words: the one more rows carry, then alphabetical.
    assert (
        item_material([("slate", True), ("tile", True), ("tile", True), ("metal", False)]) == "tile"
    )
    assert item_material([("slate", True), ("copper", True), ("metal", False)]) == "copper"
    # An engineer's row that states nothing does not hide what the others say.
    assert item_material([(None, True), ("other", True), ("metal", False)]) == "metal"


def test_a_material_that_says_nothing_is_not_counted() -> None:
    assert item_material([]) is None
    assert item_material([(None, False), ("", False), ("other", False), ("Unknown", True)]) is None
    assert item_material([("other", False), ("other", False), ("metal", False)]) == "metal"
