"""One counted item, counted once: the rule by itself (EVAL_REPORT 123).

An opening seen inside and outside is counted on the side that counts more, on one row; a
piece of outside equipment seen in two groups is suggested, never folded; the engineer's
quantity, link and ``own_item`` come first; and the rule adds to section 119's plan without
changing it.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import replace
from typing import Any

import pytest

from basis.domain import counted_items as ci
from basis.domain import site_items
from basis.vision.schemas import RoomType, normalize_room_type


def row(key: str, room: str | None, count: int | None = 1, **kw: Any) -> ci.Row:
    return ci.Row(id=uuid.uuid4(), key=key, side=ci.side_of(room), count=count, **kw)


def hosts(made: ci.Counted) -> set[uuid.UUID]:
    return {m.host for m in made.followers.values()}


# ------------------------------------------------------------------ sides


def test_every_room_type_has_a_side_and_only_the_two_outdoor_types_are_outside() -> None:
    outside = {t.value for t in RoomType if ci.side_of(t.value) == "outside"}
    assert outside == {"exterior", "parking"} == set(ci.OUTSIDE_ROOMS)
    assert ci.side_of(None) is None and ci.side_of("") is None
    # A type that does not say where its photographs were taken has no side: an unknown type
    # becomes ``other``, an unplaced group is ``ambiguous`` and ``mechanical`` is a furnace
    # room or the equipment outside. Every other type is a room indoors.
    no_side = {t.value for t in RoomType if ci.side_of(t.value) is None}
    assert no_side == {"other", "ambiguous", "mechanical"} == set(ci.NO_SIDE_ROOMS)
    assert ci.side_of(normalize_room_type("a facade nobody named")) is None


def test_an_opening_in_a_group_of_no_side_is_left_alone_and_out_of_both_sums() -> None:
    """Found in review: six windows in an ``other`` group that is really a facade were summed
    into "inside", which was then no floor."""
    front, bed = row("window", "exterior", 10), row("window", "bedroom", 4)
    facade = row("window", "other", 6, no_side=True)
    made = ci.plan([front, bed, facade], "once")
    total = made.totals[front.id]
    assert (total.outside, total.inside, total.inside_rows) == (10, 4, 1)
    assert facade.id not in made.followers and facade.id not in made.counts
    # It is very likely some of the openings counted on the carrying row: said, not folded.
    assert made.suggested == {facade.id: front.id}
    assert ci.plan([front, bed, facade], "suggest").suggested == {
        bed.id: front.id,
        facade.id: front.id,
    }
    # With no other inside row there is no second side at all, and nothing to name.
    alone = ci.plan([front, facade], "once")
    assert not alone.totals and not alone.suggested
    # A row the engineer decided is never suggested; a row in no room is not such a group.
    priced = row("window", "other", 6, no_side=True, engineer=True)
    nowhere = row("window", None, 6)
    assert not ci.plan([front, bed, priced, nowhere], "once").suggested


def test_a_quantity_that_is_not_a_count_is_named_on_the_carrying_row() -> None:
    """Forty square feet typed on the bedroom's row: nothing can be taken out of a count for
    it, so the row is out of both sums and the carrying row says it may count those windows
    again."""
    front, entry = row("window", "exterior", 10), row("window", "hallway", 1)
    bed = row("window", "bedroom", 2, engineer=True, measured=True)
    made = ci.plan([front, bed, entry], "once")
    total = made.totals[front.id]
    assert (total.count, total.inside, total.inside_rows, total.carried) == (10, 1, 1, 10)
    assert total.not_subtracted == (bed.id,) and made.not_subtracted == {bed.id: front.id}
    assert bed.id not in made.followers and bed.id not in made.counts and not total.apart
    assert total.record()["not_subtracted"] == [
        {"component": str(bed.id), "why": "the engineer's quantity is not a count"}
    ]
    assert total.formula({bed.id: '"Bed"'}).endswith(
        '; the row in "Bed" holds an engineer\'s quantity that is not a count, so nothing '
        "was taken out for it and the openings measured there may be counted here again"
    )
    # It is no side of the opening by itself, and its own item is out altogether.
    assert not ci.plan([front, bed], "once").totals
    own = row("window", "bedroom", 2, engineer=True, measured=True, free=False)
    assert not ci.plan([front, own, entry], "once").not_subtracted


def test_outdoor_equipment_in_a_mechanical_group_is_a_place_it_may_be_seen_again() -> None:
    """A condenser in the group that photographs the equipment and again in an outside group:
    suggested. A panel or a heating unit in a mechanical group is the furnace room's."""
    assert ci.equipment_place("mechanical", "ac_condenser")
    assert not ci.equipment_place("mechanical", "electrical_panel")
    assert not ci.equipment_place("mechanical", "hvac_unit")
    assert not ci.equipment_place("garage", "ac_condenser")
    assert not ci.equipment_place(None, "ac_condenser")
    assert all(ci.equipment_place(t, k) for t in ci.OUTSIDE_ROOMS for k in ci.EQUIPMENT)
    assert ci.OUTDOOR_ONLY < ci.EQUIPMENT

    def unit(key: str, room: str) -> ci.Row:
        return row(key, room, outdoors=ci.equipment_place(room, key))

    yard, outside = unit("ac_condenser", "mechanical"), unit("ac_condenser", "exterior")
    furnace, wall = unit("electrical_panel", "mechanical"), unit("electrical_panel", "exterior")
    made = ci.plan([yard, outside, furnace, wall], "once")
    assert made.suggested == {outside.id: yard.id}


def test_the_lists_are_disjoint_from_each_other_and_from_the_site_labels() -> None:
    assert not ci.OPENINGS & ci.EQUIPMENT
    assert not (ci.OPENINGS | ci.EQUIPMENT) & site_items.SITE_LABELS
    assert tuple(ci.MODES) == tuple(site_items.MODES)


# ------------------------------------------------------------------ openings, once


def test_windows_seen_inside_and_outside_are_counted_once_on_the_larger_side() -> None:
    front, side = row("window", "exterior", 13), row("window", "exterior", 11)
    bed, kitchen = row("window", "bedroom", 2), row("window", "kitchen", 3)
    made = ci.plan([bed, front, kitchen, side], "once")
    # The outside row with the largest count carries the outside sum; every other row is its.
    assert hosts(made) == {front.id}
    assert set(made.followers) == {side.id, bed.id, kitchen.id}
    assert {m.rule for m in made.followers.values()} == {"opening_counted_once"}
    assert {m.by for m in made.followers.values()} == {"basis"}
    total = made.totals[front.id]
    assert (total.count, total.counted_on, total.outside, total.inside) == (24, "outside", 24, 5)
    assert (total.outside_rows, total.inside_rows) == (2, 2)
    assert total.summed and not made.suggested
    assert total.record() == {
        "rule": "opening_counted_once",
        "count": 24,
        "counted_on": "outside",
        "outside": 24,
        "inside": 5,
        "outside_rows": 2,
        "inside_rows": 2,
    }
    assert total.formula() == (
        "counted once per property: 24 from outside (2 rows); the 5 counted from inside "
        "(2 rows) are the same openings seen from the other side"
    )


def test_the_inside_is_counted_when_it_counts_more() -> None:
    """Two outside photographs of a house photographed room by room: the rooms see more."""
    front = row("window", "exterior", 4)
    rooms = [row("window", "bedroom", 2), row("window", "kitchen", 3), row("window", "office", 2)]
    made = ci.plan([front, *rooms], "once")
    carrier = rooms[1]  # the largest count inside
    assert hosts(made) == {carrier.id}
    total = made.totals[carrier.id]
    assert (total.count, total.counted_on, total.summed) == (7, "inside", True)
    assert set(made.followers) == {front.id, rooms[0].id, rooms[2].id}


def test_a_tie_is_counted_outside_and_one_row_a_side_is_not_a_sum() -> None:
    outside, inside = row("garage_door", "exterior"), row("garage_door", "garage")
    made = ci.plan([inside, outside], "once")
    total = made.totals[outside.id]
    assert (total.count, total.counted_on, total.summed) == (1, "outside", False)
    assert set(made.followers) == {inside.id}
    assert total.formula().startswith("counted once per property: 1 from outside (1 row); the 1")


def test_the_largest_count_carries_and_the_first_of_equals() -> None:
    a, b, c = (row("window", "exterior", n) for n in (4, 9, 9))
    made = ci.plan([a, b, c, row("window", "bedroom", 1)], "once")
    assert hosts(made) == {b.id}


@pytest.mark.parametrize("rooms", [("exterior", "parking"), ("bedroom", "kitchen", "hallway")])
def test_an_opening_seen_from_one_side_only_is_left_alone(rooms: tuple[str, ...]) -> None:
    """Nothing is counted twice across the wall; the views' overlap is not this rule's."""
    made = ci.plan([row("window", r, 3) for r in rooms], "once")
    assert not (made.followers or made.suggested or made.totals)


def test_each_opening_label_is_its_own_item() -> None:
    rows = [
        row("window", "exterior", 6),
        row("window", "bedroom", 2),
        row("exterior_door", "exterior", 2),
        row("exterior_door", "hallway", 2),
        row("garage_door", "exterior", 1),
    ]
    made = ci.plan(rows, "once")
    assert set(made.totals) == {rows[0].id, rows[2].id}  # the garage door: one side only
    assert made.followers[rows[1].id].host == rows[0].id
    assert made.followers[rows[3].id].host == rows[2].id
    assert rows[4].id not in made.followers


def test_other_counted_labels_are_not_openings() -> None:
    rows = [
        row("outdoor_lighting", "exterior", 8),
        row("outdoor_lighting", "hallway", 1),
        row("interior_door", "exterior", 1),
        row("interior_door", "bedroom", 1),
        row("light_fixture", "exterior", 1),
        row("light_fixture", "kitchen", 4),
    ]
    made = ci.plan(rows, "once")
    assert not (made.followers or made.suggested or made.totals)


def test_a_row_in_no_room_and_a_row_with_no_count_are_left_alone() -> None:
    nowhere = row("window", None, 3)
    uncounted = row("window", "bedroom", None)
    outside, inside = row("window", "exterior", 5), row("window", "kitchen", 2)
    made = ci.plan([nowhere, uncounted, outside, inside], "once")
    assert set(made.followers) == {inside.id}
    assert made.totals[outside.id].inside == 2 and made.totals[outside.id].inside_rows == 1
    # And with them only, there is no second side.
    assert not ci.plan([nowhere, uncounted, outside], "once").followers


def test_a_row_that_is_not_free_is_out_of_the_rule_and_out_of_the_count() -> None:
    """``own_item``, the engineer's link, a renovation project's row: counted on its own."""
    own = row("window", "bedroom", 4, free=False)
    outside, inside = row("window", "exterior", 5), row("window", "kitchen", 2)
    made = ci.plan([own, outside, inside], "once")
    assert own.id not in made.followers and own.id not in made.totals
    assert (made.totals[outside.id].count, made.totals[outside.id].inside) == (5, 2)
    # With the only inside row taken out, the opening has one side and nothing is folded.
    assert not ci.plan([own, outside], "once").followers


# ------------------------------------------------------------------ which row carries


def test_the_row_that_carried_keeps_the_carry_when_another_row_counts_more() -> None:
    front = row("window", "exterior", 6, carried=True)
    side, bed = row("window", "exterior", 7), row("window", "bedroom", 2)
    made = ci.plan([side, bed, front], "once")
    assert hosts(made) == {front.id} and set(made.followers) == {side.id, bed.id}
    assert made.totals[front.id].count == 13


def test_the_row_that_carried_keeps_the_carry_from_the_side_that_is_not_counted() -> None:
    """The rooms' rows now count more: the property's count is theirs, the row is the same."""
    front = row("window", "exterior", 6, carried=True)
    bed, den = row("window", "bedroom", 5), row("window", "den", 4)
    made = ci.plan([bed, den, front], "once")
    total = made.totals[front.id]
    assert (total.count, total.counted_on, total.carried) == (9, "inside", 9)
    assert set(made.followers) == {bed.id, den.id}


def test_with_no_row_that_carried_a_row_nobody_decided_carries() -> None:
    priced = row("window", "exterior", 9, engineer=True)
    side, bed = row("window", "exterior", 4), row("window", "bedroom", 2)
    made = ci.plan([priced, side, bed], "once")
    assert set(made.totals) == {side.id} and set(made.followers) == {bed.id}
    # Only the other side has a row nobody decided: it carries what is left, none, so it is
    # folded into the row apart (no line of 0 prints) and keeps its record.
    outside = row("window", "exterior", 9, engineer=True)
    made = ci.plan([outside, bed], "once")
    assert set(made.totals) == {bed.id} and made.totals[bed.id].carried == 0
    assert made.followers == {bed.id: ci.Membership(outside.id, "basis", ci.RULE_OPENING)}
    assert made.totals[bed.id].record()["folded_into"] == str(outside.id)


# ------------------------------------------------------------------ what the engineer set


def test_a_count_typed_on_a_rooms_row_is_the_rooms_and_the_carrying_row_holds_the_rest() -> None:
    """Found in review: typed on the bedroom's row, 2 became the property's count."""
    front = row("window", "exterior", 6, carried=True)
    side, entry = row("window", "exterior", 4), row("window", "hallway", 1)
    bed = row("window", "bedroom", 2, quantity=2, engineer=True)
    made = ci.plan([front, side, bed, entry], "once")
    total = made.totals[front.id]
    assert (total.count, total.outside, total.inside, total.carried) == (10, 10, 3, 8)
    assert total.apart == (ci.Apart(bed.id, 2, "engineer"),) and total.line == 10
    assert bed.id not in made.followers and set(made.followers) == {side.id, entry.id}
    assert not made.over and not total.below and total.summed
    # One window, the engineer says: it is the bedroom's count in the inside sum.
    one = row("window", "bedroom", 2, quantity=1, engineer=True)
    total = ci.plan([front, side, one, entry], "once").totals[front.id]
    assert (total.inside, total.carried, total.line) == (2, 9, 10)
    # Twelve: now the rooms count more, and the property's count follows them.
    many = row("window", "bedroom", 2, quantity=12, engineer=True)
    total = ci.plan([front, side, many, entry], "once").totals[front.id]
    assert (total.count, total.counted_on, total.carried, total.line) == (13, "inside", 1, 13)


@pytest.mark.parametrize("side", ["bedroom", "exterior"])
def test_a_row_the_engineer_decided_stands_apart_with_its_own_count(side: str) -> None:
    """A unit price, a class, an age, a removal or a material on a row that does not carry:
    the row keeps its count and the carrying row holds the rest of the property's."""
    front = row("window", "exterior", 6, carried=True)
    other, entry = row("window", "exterior", 4), row("window", "hallway", 3)
    decided = row("window", side, 2, engineer=True, why=("unit price",))
    made = ci.plan([front, other, decided, entry], "once")
    total = made.totals[front.id]
    assert total.apart == (ci.Apart(decided.id, 2, "photographs", ("unit price",)),)
    assert decided.id not in made.followers and decided.id not in made.suggested
    outside = 12 if side == "exterior" else 10
    assert (total.count, total.carried, total.line) == (outside, outside - 2, outside)
    assert total.record()["carried"] == outside - 2
    assert total.record()["apart"] == [
        {"component": str(decided.id), "count": 2, "by": "photographs", "why": ["unit price"]}
    ]


def test_the_record_and_formula_are_unchanged_when_no_engineer_set_anything() -> None:
    front, bed = row("window", "exterior", 6), row("window", "bedroom", 2)
    total = ci.plan([front, bed], "once").totals[front.id]
    assert set(total.record()) == {
        "rule",
        "count",
        "counted_on",
        "outside",
        "inside",
        "outside_rows",
        "inside_rows",
    }
    assert total.formula() == (
        "counted once per property: 6 from outside (1 row); the 2 counted from inside "
        "(1 row) are the same openings seen from the other side"
    )


def test_the_formula_names_each_row_apart_and_what_is_left() -> None:
    front = row("window", "exterior", 6, carried=True)
    bed = row("window", "bedroom", 2, quantity=2, engineer=True, why=("quantity",))
    den = row("window", "den", 1, engineer=True, why=("unit price", "age"))
    total = ci.plan([front, bed, den], "once").totals[front.id]
    said = total.formula({bed.id: '"Bed"', den.id: '"Den"'})
    # The subtraction across the wall is the rule's premise: it is said, not silent.
    assert said.endswith(
        '; less 2 on the row in "Bed" (quantity), 1 on the row in "Den" (unit price, age), '
        "which the engineer set and which stand on their own lines, taken to be among the 6: "
        "this row holds the other 3"
    )
    one = ci.plan([front, bed], "once").totals[front.id].formula({bed.id: '"Bed"'})
    assert one.endswith(
        '; less 2 on the row in "Bed" (quantity), which the engineer set and which stands on '
        "its own line, taken to be among the 6: this row holds the other 4"
    )
    assert "another photo group" in total.formula()  # a row whose group is not known


def test_a_count_typed_on_the_carrying_row_is_what_it_is_priced_at() -> None:
    front = row("window", "exterior", 6, quantity=8, engineer=True, carried=True)
    side, bed = row("window", "exterior", 4), row("window", "bedroom", 3)
    total = ci.plan([front, side, bed], "once").totals[front.id]
    # The photographs' counts stay: the carrying row's own is still its six.
    assert (total.count, total.outside, total.inside) == (10, 10, 3)
    assert (total.engineer_count, total.carried, total.line) == (8, 8, 8)
    assert total.record()["engineer_count"] == 8 and "carried" not in total.record()
    assert total.formula().endswith("; this row is priced at the engineer's count, 8")
    assert not total.summed and not total.below  # an engineer's count is not Basis's sum


def test_a_count_typed_below_what_the_other_side_shows_is_said() -> None:
    side, bed = row("window", "exterior", 4), row("window", "bedroom", 3)
    low = row("window", "exterior", 6, quantity=2, engineer=True, carried=True)
    assert ci.plan([low, side, bed], "once").totals[low.id].below
    enough = row("window", "exterior", 6, quantity=3, engineer=True, carried=True)
    assert not ci.plan([enough, side, bed], "once").totals[enough.id].below
    # With a room's row apart the line is the two together.
    apart = row("window", "bedroom", 3, quantity=1, engineer=True)
    total = ci.plan([low, side, apart], "once").totals[low.id]
    assert (total.inside, total.line, total.below) == (1, 3, False)


def test_both_counts_stand_as_typed() -> None:
    front = row("window", "exterior", 6, quantity=7, engineer=True, carried=True)
    side = row("window", "exterior", 4)
    bed = row("window", "bedroom", 2, quantity=2, engineer=True)
    total = ci.plan([front, side, bed], "once").totals[front.id]
    assert (total.carried, total.line, [a.count for a in total.apart]) == (7, 9, [2])
    assert "this row holds the other" not in total.formula()


def test_rows_apart_that_count_more_than_the_property_are_flagged_and_left_alone() -> None:
    front = row("window", "exterior", 6, carried=True)
    side = row("window", "exterior", 4, engineer=True)
    bed = row("window", "bedroom", 8, engineer=True)
    made = ci.plan([front, side, bed], "once")
    total = made.totals[front.id]
    assert (total.count, total.carried, total.over) == (10, 0, True)
    assert made.over == {front.id, side.id, bed.id}


def test_when_the_engineer_decided_every_row_each_stands_and_is_flagged() -> None:
    rows = [
        row("window", "exterior", 6, engineer=True),
        row("window", "exterior", 4, engineer=True),
        row("window", "bedroom", 2, quantity=2, engineer=True),
    ]
    made = ci.plan(rows, "once")
    assert not made.followers and not made.totals and not made.suggested
    assert made.over == {r.id for r in rows}


def test_a_row_with_a_typed_count_and_no_photograph_count_still_counts() -> None:
    front = row("window", "exterior", 6, carried=True)
    typed = row("window", "bedroom", None, quantity=3, engineer=True)
    total = ci.plan([front, typed], "once").totals[front.id]
    assert (total.inside, total.inside_rows, total.carried) == (3, 1, 3)


# ------------------------------------------------------------------ the edges of the carry


def test_a_row_apart_is_never_elected_when_the_carrying_row_goes() -> None:
    """The row that carried was removed while the bedroom's row stood apart with a typed 2.
    The bedroom's row must not become the carrying row (its 2 would be reread as the line's
    number): a row nobody decided takes the carry and holds the rest."""
    side, entry = row("window", "exterior", 4), row("window", "hallway", 1)
    bed = row("window", "bedroom", 2, quantity=2, engineer=True, why=("quantity",))
    made = ci.plan([bed, side, entry], "once")
    assert set(made.totals) == {side.id}
    total = made.totals[side.id]
    assert (total.count, total.carried, total.engineer_count) == (4, 2, None)
    assert made.counts == {side.id: 2, bed.id: 2}


def test_the_only_row_of_the_counted_side_decided_leaves_the_carry_to_the_other_side() -> None:
    outside = row("window", "exterior", 9, engineer=True, why=("class",))
    bed, den = row("window", "bedroom", 2), row("window", "kitchen", 3)
    made = ci.plan([outside, bed, den], "once")
    # The first row nobody decided on the other side, in the rows' order, is elected: nothing
    # of the nine is left for it, so it and the den's row fold into the engineer's row, which
    # holds the nine. No line of 0.
    assert set(made.totals) == {bed.id}
    assert {r: m.host for r, m in made.followers.items()} == {
        bed.id: outside.id,
        den.id: outside.id,
    }
    total = made.totals[bed.id]
    assert (total.count, total.counted_on, total.carried, total.line) == (9, "outside", 0, 9)
    assert total.folded_into == outside.id and not made.over


def test_a_carrying_row_that_holds_none_folds_into_the_largest_row_apart() -> None:
    """The garage door: seen from the drive (carried before) and from inside, the engineer's
    price on the garage's row. The garage's row holds the door; the drive's row, holding none,
    is folded into it, record kept. Two rows apart: the larger takes the fold; equal, the
    first."""
    drive = row("garage_door", "exterior", 1, carried=True)
    garage = row("garage_door", "garage", 1, engineer=True, why=("unit price",))
    made = ci.plan([drive, garage], "once")
    assert made.followers == {drive.id: ci.Membership(garage.id, "basis", ci.RULE_OPENING)}
    assert made.totals[drive.id].carried == 0 and made.counts == {garage.id: 1, drive.id: 0}
    front = row("window", "exterior", 6, carried=True)
    side = row("window", "exterior", 4, engineer=True)
    bed = row("window", "bedroom", 6, engineer=True)
    entry = row("window", "hallway", 1)
    made = ci.plan([front, side, bed, entry], "once")
    assert made.totals[front.id].carried == 0
    assert {r: m.host for r, m in made.followers.items()} == {front.id: bed.id, entry.id: bed.id}
    # Equal rows apart that hold more than the count (4 + 5 outside, 5 inside: 9, apart 10):
    # the first of them takes the fold, and the rows are flagged as over.
    small = row("window", "exterior", 4, carried=True)
    even = row("window", "exterior", 5, engineer=True)
    made = ci.plan([small, even, row("window", "bedroom", 5, engineer=True)], "once")
    assert made.followers[small.id].host == even.id and small.id in made.over


def test_a_carrying_row_the_engineer_decided_stands_even_at_none() -> None:
    """Folding it would set aside its class: it stands at 0 with the rows apart, flagged."""
    front = row("window", "exterior", 6, carried=True, engineer=True, why=("class",))
    bed = row("window", "bedroom", 6, engineer=True)
    side = row("window", "exterior", 4, engineer=True)
    made = ci.plan([front, bed, side], "once")
    assert front.id not in made.followers and made.totals[front.id].carried == 0
    assert made.totals[front.id].folded_into is None


def test_rows_apart_on_both_sides_are_both_taken_out() -> None:
    front = row("window", "exterior", 6, carried=True)
    side = row("window", "exterior", 4, engineer=True, why=("unit price",))
    bed = row("window", "bedroom", 2, engineer=True, why=("age",))
    entry = row("window", "hallway", 1)
    total = ci.plan([front, side, bed, entry], "once").totals[front.id]
    assert (total.count, total.carried, total.line) == (10, 4, 10)
    assert [a.count for a in total.apart] == [4, 2]


def test_the_carrying_row_never_goes_below_nothing() -> None:
    front = row("window", "exterior", 1, carried=True)
    bed = row("window", "bedroom", 2, quantity=7, engineer=True)
    den = row("window", "kitchen", 1, quantity=5, engineer=True)
    side = row("window", "exterior", 1, quantity=9, engineer=True)
    made = ci.plan([front, bed, den, side], "once")
    total = made.totals[front.id]
    assert (total.count, total.carried, total.rest) == (12, 0, 0) and total.over
    assert made.over == {front.id, bed.id, den.id, side.id}


def test_no_arrangement_of_rows_loses_a_count() -> None:
    """Whatever the engineer decided, on whichever rows, with or without a row that carried:
    what the rows of an opening are priced at together is never fewer than the side that
    counts more (unless the engineer typed the carrying row's number, which is theirs), no
    row is priced below nothing, and a typed number is exactly what its row is priced at."""
    rng = random.Random(123)
    for _trial in range(4000):
        rows = []
        for _ in range(rng.randint(2, 6)):
            decided = rng.random() < 0.5
            typed = rng.randint(1, 12) if decided and rng.random() < 0.5 else None
            rows.append(
                row(
                    "window",
                    rng.choice(["exterior", "parking", "bedroom", "kitchen"]),
                    rng.choice([None, 1, 2, 3, 5, 8]) if typed is not None else rng.randint(1, 9),
                    quantity=typed,
                    engineer=decided,
                )
            )
        if rng.random() < 0.6:
            at = rng.randrange(len(rows))
            rows[at] = replace(rows[at], carried=True)
        made = ci.plan(rows, "once")
        both = {r.side for r in rows} == {"inside", "outside"}
        assert both or not (made.totals or made.followers or made.over)
        if not both:
            continue
        priced = {r.id: r.own or 0 for r in rows if r.id not in made.followers}
        priced.update(made.counts)
        assert all(n >= 0 for n in priced.values())
        assert len(made.totals) <= 1
        carrier = next(iter(made.totals), None)
        for r in rows:
            if r.quantity is not None:
                assert priced[r.id] == r.quantity, "a typed number is what the row is priced at"
            if r.engineer:
                assert r.id not in made.followers, "nothing an engineer set is written at 0"
            if r.engineer and not r.carried:
                assert r.id != carrier, "a row an engineer decided is never elected"

        def own(r: ci.Row, carrier: uuid.UUID | None = carrier) -> int:
            return (r.count if r.id == carrier and r.carried else r.own) or 0

        larger = max(
            sum(own(r) for r in rows if r.side == "outside"),
            sum(own(r) for r in rows if r.side == "inside"),
        )
        typed_carrier = carrier is not None and made.totals[carrier].engineer_count is not None
        if not typed_carrier:
            assert sum(priced.values()) >= larger, "a count was lost"
        if carrier is None:
            assert not made.followers and made.over == {r.id for r in rows}
        else:
            total = made.totals[carrier]
            carrier_row = next(r for r in rows if r.id == carrier)
            if total.carried == 0 and total.apart and not carrier_row.engineer:
                # No line of 0 prints: it is folded into a row apart, record kept.
                assert made.followers[carrier].host in {a.id for a in total.apart}


# ------------------------------------------------------------------ a link across the wall


def test_a_row_the_engineer_linked_across_the_wall_still_counts_on_its_side() -> None:
    """Found in review: two windows outside, five and one inside, and the engineer linked the
    one to the outside row. Inside counts six, not five: the link says whose line the row is
    on, not that the room has no window."""
    a, b, c = row("window", "exterior", 2), row("window", "bedroom", 5), row("window", "den", 1)
    items = site_items.plan([site_row(a), site_row(b), site_row(c, same_as=a.id)], "once")
    extended, made = ci.extend(items, [a, b, c], "once")
    total = made.totals[b.id]
    assert (total.count, total.counted_on, total.inside, total.inside_rows) == (6, "inside", 6, 2)
    # The linked row is still the engineer's fold, now on the row that carries the opening.
    assert extended.followers[c.id] == site_items.Membership(b.id, "engineer", "same_item_as")
    assert extended.followers[a.id].host == b.id and c.id not in made.counts


def test_a_link_between_two_rows_of_one_side_says_their_views_overlap() -> None:
    """The engineer linked the side's row to the front's: the same windows, seen twice. Its
    count is the front's and stays out of the outside sum."""
    front, side = row("window", "exterior", 6), row("window", "exterior", 6)
    bed = row("window", "bedroom", 2)
    items = site_items.plan(
        [site_row(front), site_row(side, same_as=front.id), site_row(bed)], "once"
    )
    _, made = ci.extend(items, [front, side, bed], "once")
    assert (made.totals[front.id].outside, made.totals[front.id].outside_rows) == (6, 1)


def test_a_linked_row_is_the_only_row_of_its_side() -> None:
    """One row outside, one inside, linked by the engineer: the opening still has two sides,
    and the row that carries holds the larger."""
    out, bed = row("window", "exterior", 2), row("window", "bedroom", 3)
    items = site_items.plan([site_row(out), site_row(bed, same_as=out.id)], "once")
    extended, made = ci.extend(items, [out, bed], "once")
    total = made.totals[out.id]
    assert (total.count, total.counted_on, total.carried) == (3, "inside", 3)
    assert extended.followers[bed.id].by == "engineer"


# ------------------------------------------------------------------ equipment


@pytest.mark.parametrize("mode", ["once", "suggest"])
@pytest.mark.parametrize("key", sorted(ci.EQUIPMENT))
def test_outside_equipment_in_two_groups_is_suggested_never_folded(mode: str, key: str) -> None:
    first, second, third = row(key, "exterior"), row(key, "exterior"), row(key, "parking")
    made = ci.plan([first, second, third], mode)  # type: ignore[arg-type]
    assert made.suggested == {second.id: first.id, third.id: first.id}
    assert not made.followers and not made.totals


def test_equipment_inside_or_in_one_outside_group_is_not_suggested() -> None:
    rows = [
        row("electrical_panel", "kitchen"),
        row("electrical_panel", "garage"),
        row("electrical_panel", "exterior"),
        row("hvac_unit", "basement"),
        row("hvac_unit", "exterior"),
        row("ac_condenser", "exterior", 2),
    ]
    made = ci.plan(rows, "once")
    assert not (made.followers or made.suggested or made.totals)


def test_the_equipment_row_with_the_largest_count_is_the_one_named() -> None:
    one, two = row("signage", "exterior", 1), row("signage", "exterior", 2)
    assert ci.plan([one, two], "once").suggested == {one.id: two.id}


def test_a_measured_equipment_row_is_named_and_never_suggested() -> None:
    first = row("ac_condenser", "exterior")
    typed = row("ac_condenser", "exterior", quantity=1, engineer=True)
    also = row("ac_condenser", "exterior", engineer=True)  # a unit price
    made = ci.plan([first, typed, also], "once")
    assert made.suggested == {first.id: typed.id}


def test_equipment_that_is_not_free_is_neither_named_nor_suggested() -> None:
    own = row("ac_condenser", "exterior", free=False)
    one = row("ac_condenser", "exterior")
    assert not ci.plan([own, one], "once").suggested
    two = row("ac_condenser", "exterior")
    assert ci.plan([own, one, two], "once").suggested == {two.id: one.id}


# ------------------------------------------------------------------ the other settings


def test_per_group_does_nothing() -> None:
    rows = [
        row("window", "exterior", 5),
        row("window", "bedroom", 2),
        row("ac_condenser", "exterior"),
        row("ac_condenser", "exterior"),
    ]
    made = ci.plan(rows, "per_group")
    assert not (made.followers or made.suggested or made.totals)


def test_suggest_folds_nothing_and_suggests_the_uncounted_sides_rows() -> None:
    front, side = row("window", "exterior", 13), row("window", "exterior", 11)
    bed, kitchen = row("window", "bedroom", 2), row("window", "kitchen", 3)
    typed = row("window", "office", 2, engineer=True)
    made = ci.plan([front, side, bed, kitchen, typed], "suggest")
    assert not made.followers and not made.totals
    assert made.suggested == {bed.id: front.id, kitchen.id: front.id}


# ------------------------------------------------------------------ with section 119's plan


def site_row(r: ci.Row, **kw: Any) -> site_items.Row:
    return site_items.Row(id=r.id, key=r.key, engineer=r.engineer, **kw)


def test_the_site_plan_is_returned_as_it_was_when_the_rule_finds_nothing() -> None:
    drive = [row("driveway", "exterior"), row("driveway", "exterior")]
    lone = row("window", "bedroom", 2)
    items = site_items.plan([site_row(r) for r in (*drive, lone)], "once")
    extended, made = ci.extend(items, [*drive, lone], "once")
    assert extended is items and made.totals == {} and not made.over


def test_both_rules_apply_side_by_side() -> None:
    drive = [row("driveway", "exterior"), row("driveway", "exterior")]
    patio = [row("patio", "exterior"), row("patio", "exterior")]
    outside, inside = row("window", "exterior", 6), row("window", "bedroom", 2)
    unit = [row("ac_condenser", "exterior"), row("ac_condenser", "exterior")]
    rows = [*drive, *patio, inside, outside, *unit]
    items = site_items.plan([site_row(r) for r in rows], "once")
    extended, made = ci.extend(items, rows, "once")
    totals = made.totals
    assert extended.followers[drive[1].id] == items.followers[drive[1].id]
    assert extended.followers[inside.id].host == outside.id
    assert extended.suggested == {patio[1].id: patio[0].id, unit[1].id: unit[0].id}
    assert extended.carried == {drive[0].id: (drive[1].id,), outside.id: (inside.id,)}
    assert set(totals) == {outside.id}
    # Each setting is its own: the site rule off, the counted rule on, and the reverse.
    off = site_items.plan([site_row(r) for r in rows], "per_group")
    only_counted, _ = ci.extend(off, rows, "once")
    assert set(only_counted.followers) == {inside.id}
    only_site, none = ci.extend(items, rows, "per_group")
    assert only_site is items and none.totals == {}


def test_a_row_the_engineer_linked_follows_the_carrier_of_the_row_it_names() -> None:
    """The engineer said the office's window row is the bedroom's; the rule then folds the
    bedroom's row onto the outside: the office's row follows it there, still the engineer's."""
    outside, bed = row("window", "exterior", 6), row("window", "bedroom", 2)
    office = row("window", "office", 1, free=False)
    rows = [outside, bed, office]
    items = site_items.plan(
        [site_row(outside), site_row(bed), site_row(office, same_as=bed.id)], "once"
    )
    assert items.followers[office.id].host == bed.id
    extended, made = ci.extend(items, rows, "once")
    totals = made.totals
    assert extended.followers[office.id] == site_items.Membership(
        outside.id, "engineer", "same_item_as"
    )
    assert extended.followers[bed.id].host == outside.id
    assert extended.carried == {outside.id: (bed.id, office.id)}
    assert totals[outside.id].count == 6


def test_a_row_the_site_plan_already_folded_is_not_counted_again() -> None:
    """Two rows the engineer linked: the linked row is out of the count on its side."""
    outside, also = row("window", "exterior", 6), row("window", "exterior", 6)
    bed = row("window", "bedroom", 2)
    items = site_items.plan(
        [site_row(outside), site_row(also, same_as=outside.id), site_row(bed)], "once"
    )
    extended, made = ci.extend(items, [outside, also, bed], "once")
    totals = made.totals
    assert totals[outside.id].count == 6 and totals[outside.id].outside_rows == 1
    assert extended.followers[also.id].by == "engineer"
    assert extended.followers[bed.id].by == "basis"


# --------------------------------------------------------------------------- read in slices


def test_the_slices_reason_is_written_and_found_in_a_rooms_review_reason() -> None:
    """EVAL_REPORT 121: an outside room read in several slices says so on the room, and the
    assets step finds that part of the room's reason whatever else is joined to it."""
    assert ci.slices_reason(2) == "outside_slices:2"
    assert ci.slices_in("outside_slices:3") == "outside_slices:3"
    assert ci.slices_in("dropped_objects:1; outside_slices:2") == "outside_slices:2"
    assert ci.slices_in("outside_slices:2 ;dropped_objects:1") == "outside_slices:2"
    for other in (None, "", "dropped_objects:2", "single_photo", "not outside_slices:2", 7):
        assert ci.slices_in(other) is None, other
