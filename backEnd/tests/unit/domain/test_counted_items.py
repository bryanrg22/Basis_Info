"""One counted item, counted once: the rule by itself (EVAL_REPORT 120).

An opening seen inside and outside is counted on the side that counts more, on one row; a
piece of outside equipment seen in two groups is suggested, never folded; the engineer's
quantity, link and ``own_item`` come first; and the rule adds to section 119's plan without
changing it.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from basis.domain import counted_items as ci
from basis.domain import site_items
from basis.vision.schemas import RoomType


def row(key: str, room: str | None, count: int | None = 1, **kw: Any) -> ci.Row:
    return ci.Row(id=uuid.uuid4(), key=key, side=ci.side_of(room), count=count, **kw)


def hosts(made: ci.Counted) -> set[uuid.UUID]:
    return {m.host for m in made.followers.values()}


# ------------------------------------------------------------------ sides


def test_every_room_type_has_a_side_and_only_the_two_outdoor_types_are_outside() -> None:
    outside = {t.value for t in RoomType if ci.side_of(t.value) == "outside"}
    assert outside == {"exterior", "parking"} == set(ci.OUTSIDE_ROOMS)
    assert all(ci.side_of(t.value) in ("inside", "outside") for t in RoomType)
    assert ci.side_of(None) is None and ci.side_of("") is None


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


# ------------------------------------------------------------------ the engineer's quantity


def test_the_engineers_quantity_carries_the_item_whichever_row_it_is_on() -> None:
    outside = [row("window", "exterior", 13), row("window", "exterior", 11)]
    typed = row("window", "bedroom", 2, quantity=True)
    other = row("window", "kitchen", 3)
    made = ci.plan([*outside, typed, other], "once")
    assert hosts(made) == {typed.id}
    assert set(made.followers) == {outside[0].id, outside[1].id, other.id}
    assert not made.totals  # the quantity is the engineer's, not a sum of Basis's


def test_two_rows_the_engineer_measured_both_count() -> None:
    first = row("window", "exterior", 13, quantity=True)
    second = row("window", "bedroom", 2, quantity=True)
    rest = [row("window", "exterior", 11), row("window", "kitchen", 3)]
    made = ci.plan([rest[0], second, first, rest[1]], "once")
    assert hosts(made) == {second.id}  # the first in the rows' order
    assert set(made.followers) == {r.id for r in rest}
    assert first.id not in made.followers and not made.totals


def test_a_measured_row_with_no_count_still_carries() -> None:
    typed = row("window", "exterior", None, quantity=True)
    inside = row("window", "bedroom", 2)
    made = ci.plan([typed, inside], "once")
    assert made.followers[inside.id].host == typed.id and not made.totals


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
        row("electrical_panel", "mechanical"),
        row("electrical_panel", "garage"),
        row("electrical_panel", "exterior"),
        row("hvac_unit", "mechanical"),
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
    typed = row("ac_condenser", "exterior", quantity=True)
    also = row("ac_condenser", "exterior", quantity=True)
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
    typed = row("window", "office", 2, quantity=True)
    made = ci.plan([front, side, bed, kitchen, typed], "suggest")
    assert not made.followers and not made.totals
    assert made.suggested == {bed.id: front.id, kitchen.id: front.id}


# ------------------------------------------------------------------ with section 119's plan


def site_row(r: ci.Row, **kw: Any) -> site_items.Row:
    return site_items.Row(id=r.id, key=r.key, quantity=r.quantity, **kw)


def test_the_site_plan_is_returned_as_it_was_when_the_rule_finds_nothing() -> None:
    drive = [row("driveway", "exterior"), row("driveway", "exterior")]
    lone = row("window", "bedroom", 2)
    items = site_items.plan([site_row(r) for r in (*drive, lone)], "once")
    extended, totals = ci.extend(items, [*drive, lone], "once")
    assert extended is items and totals == {}


def test_both_rules_apply_side_by_side() -> None:
    drive = [row("driveway", "exterior"), row("driveway", "exterior")]
    patio = [row("patio", "exterior"), row("patio", "exterior")]
    outside, inside = row("window", "exterior", 6), row("window", "bedroom", 2)
    unit = [row("ac_condenser", "exterior"), row("ac_condenser", "exterior")]
    rows = [*drive, *patio, inside, outside, *unit]
    items = site_items.plan([site_row(r) for r in rows], "once")
    extended, totals = ci.extend(items, rows, "once")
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
    assert only_site is items and none == {}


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
    extended, totals = ci.extend(items, rows, "once")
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
    extended, totals = ci.extend(items, [outside, also, bed], "once")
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
