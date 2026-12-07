"""One site item, one row: the rule (EVAL_REPORT 119; ``basis.domain.site_items``).

Live run 8 wrote the property's one driveway as four rows and its one fence as three, one per
photo group that shows it. The rule here decides which rows are one item: the engineer's link
first, then the engineer's quantity, then ``SITE_ITEMS``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from basis.domain import site_items
from basis.domain.site_items import Membership, Row, plan


def ids(n: int) -> list[uuid.UUID]:
    return [uuid.UUID(int=i + 1) for i in range(n)]


def test_once_folds_a_once_label_on_its_first_row_and_keeps_every_other_label() -> None:
    a, b, c, d, e = ids(5)
    rows = [Row(a, "driveway"), Row(b, "window"), Row(c, "driveway"), Row(d, "driveway")]
    made = plan([*rows, Row(e, "roof")], "once")
    assert made.followers == {
        c: Membership(a, "basis", "once_per_property"),
        d: Membership(a, "basis", "once_per_property"),
    }
    assert made.carried == {a: (c, d)} and made.suggested == {}


@pytest.mark.parametrize("label", sorted(site_items.ONCE))
def test_every_once_label_folds(label: str) -> None:
    a, b = ids(2)
    assert plan([Row(a, label), Row(b, label)], "once").followers == {
        b: Membership(a, "basis", "once_per_property")
    }


@pytest.mark.parametrize("label", sorted(site_items.SUGGESTED))
def test_a_suggested_label_is_never_folded_by_basis(label: str) -> None:
    """A porch is counted: two rows folded into one would halve the count a price multiplies."""
    a, b, c = ids(3)
    made = plan([Row(a, label), Row(b, label), Row(c, label)], "once")
    assert made.followers == {} and made.suggested == {b: a, c: a}


def test_the_two_lists_do_not_overlap_and_a_roof_is_in_neither() -> None:
    assert not site_items.ONCE & site_items.SUGGESTED
    assert site_items.SITE_LABELS.isdisjoint({"roof", "siding", "gutter", "landscaping"})


def test_suggest_folds_nothing_and_per_group_says_nothing() -> None:
    a, b, c, d = ids(4)
    rows = [Row(a, "driveway"), Row(b, "driveway"), Row(c, "patio"), Row(d, "patio")]
    suggested = plan(rows, "suggest")
    assert suggested.followers == {} and suggested.suggested == {b: a, d: c}
    nothing = plan(rows, "per_group")
    assert not nothing and nothing.followers == {} and nothing.suggested == {}


def test_the_row_holding_an_engineers_value_carries_the_item_wherever_it_is() -> None:
    a, b, c = ids(3)
    made = plan([Row(a, "fence"), Row(b, "fence", engineer=True), Row(c, "fence")], "once")
    assert set(made.followers) == {a, c}
    assert {m.host for m in made.followers.values()} == {b}


def test_two_rows_holding_engineers_values_both_stand() -> None:
    """A front fence and a back fence, each measured or priced: neither is folded, and
    neither is suggested (EVAL_REPORT 119.8: a folded row's unit price was dropped)."""
    a, b, c = ids(3)
    rows = [Row(a, "fence", engineer=True), Row(b, "fence", engineer=True), Row(c, "fence")]
    made = plan(rows, "once")
    assert made.followers == {c: Membership(a, "basis", "once_per_property")}
    assert plan(rows, "suggest").suggested == {c: a}  # and never suggested either


def test_own_item_is_left_alone_and_never_carries_the_others() -> None:
    a, b, c = ids(3)
    made = plan([Row(a, "fence", own=True), Row(b, "fence"), Row(c, "fence")], "once")
    assert made.followers == {c: Membership(b, "basis", "once_per_property")}
    assert plan([Row(a, "patio"), Row(b, "patio", own=True)], "once").suggested == {}


def test_the_engineers_link_works_for_any_label_and_whatever_the_setting() -> None:
    a, b = ids(2)
    for mode in site_items.MODES:
        made = plan([Row(a, "ac_condenser"), Row(b, "ac_condenser", same_as=a)], mode)  # type: ignore[arg-type]
        assert made.followers == {b: Membership(a, "engineer", "same_item_as")}
        assert made.carried == {a: (b,)}


def test_a_linked_row_holds_no_quantity_even_when_one_stands_on_it() -> None:
    """The link says the other row's quantity is the item's: the one way a row holding an
    engineer's value is written at 0, because the engineer said so."""
    a, b = ids(2)
    made = plan([Row(a, "fence", engineer=True), Row(b, "fence", engineer=True, same_as=a)], "once")
    assert made.followers == {b: Membership(a, "engineer", "same_item_as")}


def test_a_link_follows_a_chain_to_its_end_and_through_basis_s_own_fold() -> None:
    a, b, c, d = ids(4)
    chain = plan([Row(a, "porch"), Row(b, "porch", same_as=a), Row(c, "porch", same_as=b)], "once")
    assert {m.host for m in chain.followers.values()} == {a}
    # d is linked to b, which Basis folds onto a: d is a's item too.
    made = plan([Row(a, "driveway"), Row(b, "driveway"), Row(d, "parking_lot", same_as=b)], "once")
    assert made.followers[d] == Membership(a, "engineer", "same_item_as")
    assert made.carried == {a: (b, d)}


def test_a_link_to_nothing_to_itself_or_round_a_cycle_is_no_link() -> None:
    a, b, c = ids(3)
    gone = uuid.UUID(int=99)
    assert not plan([Row(a, "porch", same_as=gone)], "per_group")
    assert not plan([Row(a, "porch", same_as=a)], "per_group")
    cycle = plan([Row(a, "window", same_as=b), Row(b, "window", same_as=a)], "per_group")
    assert cycle.followers == {}
    # A dangling link on a once label leaves the row to Basis's rule.
    made = plan([Row(a, "fence"), Row(b, "fence", same_as=gone), Row(c, "fence")], "once")
    assert set(made.followers) == {b, c}
    assert made.followers[b] == Membership(a, "basis", "once_per_property")


def test_a_link_between_two_schedules_is_no_link() -> None:
    """A renovation project's row and the acquisition's are scheduled apart: the report folds
    a row only into a line of its own schedule."""
    a, b, c = ids(3)
    crossed = plan([Row(a, "driveway"), Row(b, "driveway", same_as=a, scope="drive-2025")], "once")
    assert not crossed  # no link, and Basis's rule does not fold across schedules either
    inside = [Row(a, "porch", scope="p"), Row(b, "porch", same_as=a, scope="p")]
    assert plan(inside, "per_group").followers == {b: Membership(a, "engineer", "same_item_as")}
    # Through a chain too: c names b, b names a row of another schedule.
    chained = [Row(a, "porch", scope="p"), Row(b, "porch", same_as=a), Row(c, "porch", same_as=b)]
    assert plan(chained, "per_group").followers == {c: Membership(b, "engineer", "same_item_as")}


def test_the_rule_reads_the_rows_own_label_and_the_reasons_have_their_words() -> None:
    """A rules-table alias is not in the rule: ``gate`` is a fence to the classifier and a
    counted gate to an estimator; no row of the measurement had one (EVAL_REPORT 119.8)."""
    assert {"gate", "walkway", "fencing", "asphalt", "path"}.isdisjoint(site_items.SITE_LABELS)
    a, b = ids(2)
    assert not plan([Row(a, "fence"), Row(b, "gate")], "once")
    assert site_items.FOLDED_REASON == "site:SAME_ITEM_FOLDED"
    assert site_items.CARRIER_REASON == "site:SAME_ITEM_CARRIER"


def test_a_suggested_row_the_engineer_links_is_no_longer_suggested() -> None:
    a, b = ids(2)
    made = plan([Row(a, "patio"), Row(b, "patio", same_as=a)], "once")
    assert made.suggested == {} and made.followers[b].by == "engineer"


def test_a_row_the_plan_already_sizes_once_is_not_touched() -> None:
    """A patio the sketch dimensions is measured once per property already."""
    a, b = ids(2)
    made = plan([Row(a, "patio", eligible=False), Row(b, "patio", eligible=False)], "once")
    assert not made


def test_a_study_with_no_site_label_gets_an_empty_plan() -> None:
    rows = [
        Row(i, key) for i, key in zip(ids(4), ("roof", "window", "flooring", "roof"), strict=True)
    ]
    for mode in site_items.MODES:
        assert not plan(rows, mode)  # type: ignore[arg-type]


# ------------------------------------------------------------------ the correction's fields

ASSET = "0d3b1a52-6c1e-4f55-9d1b-2f1c7d8e9a10"


@pytest.mark.parametrize(
    "after",
    [
        {"same_item_as": ASSET},
        {"same_item_as": None},
        {"own_item": True},
        {"own_item": False},
        {"own_item": None},
        {"own_item": True, "bucket": "y15"},
        {"own_item": True, "quantity": 60, "quantity_unit": "LF", "quantity_source": "tape"},
        {"bucket": "y15"},
    ],
)
def test_the_fields_that_are_accepted(after: dict[str, Any]) -> None:
    assert site_items.problems(after) == []


@pytest.mark.parametrize(
    ("after", "says"),
    [
        ({"same_item_as": "the driveway"}, "id of another row"),
        ({"same_item_as": 7}, "must be a string"),
        ({"own_item": "yes"}, "true, false or null"),
        ({"own_item": 1}, "true, false or null"),
        ({"same_item_as": ASSET, "own_item": True}, "opposite things"),
        (
            {"same_item_as": ASSET, "quantity": 5, "quantity_unit": "LF", "quantity_source": "x"},
            "no quantity of its own",
        ),
        ({"same_item_as": ASSET, "measurement": {}}, "no quantity of its own"),
    ],
)
def test_the_fields_that_are_refused(after: dict[str, Any], says: str) -> None:
    found = site_items.problems(after)
    assert found and any(says in p for p in found), found


def test_what_a_correction_asks_of_the_link() -> None:
    assert site_items.link_of({"bucket": "y15"}) is None
    assert site_items.link_of({"own_item": True}) == site_items.Link("own")
    assert site_items.link_of({"same_item_as": ASSET}) == site_items.Link("same", uuid.UUID(ASSET))
    for cleared in ({"own_item": False}, {"own_item": None}, {"same_item_as": None}):
        assert site_items.link_of(cleared) == site_items.Link("clear")
    rest, link = site_items.split({"own_item": True, "bucket": "y15"})
    assert rest == {"bucket": "y15"} and link == {"own_item": True}
