"""Window and door counts by side of the building (EVAL_REPORT 191, ``COUNTED_SIDES``).

A side's count is the largest count of any one of its photos; a photo in a group named for no
side adds nothing and is named; a side no photo shows is named, never filled; the rule stands
aside where the groups do not say the sides, and the counted-items rule then counts as
before. With image matching (EVAL_REPORT 192, ``COUNTED_SIDES_TIE``) a photo tied to a side
counts toward it and says so; two sides or a refusal leave it untied; without it the records
are the rule's, byte for byte.
"""

from __future__ import annotations

import random
import uuid
from datetime import date
from typing import Any

import pytest

from basis.domain import counted_items as ci
from basis.domain import opening_sides as os_
from basis.errors.catalogue import code_for_reason


def photo(group: str, file: str | None = None, **counts: int) -> os_.SidePhoto:
    return os_.SidePhoto(
        document=uuid.uuid4(),
        file=file or f"{group}.jpg",
        group=group,
        counts=counts,
        uploaded=date(2026, 10, 29),
    )


# The made-up house of the harness's check (evals.counts_from_sides.synthetic): front 3 and 4
# windows in two photos of one wall, left 2, right 3, rear not photographed, and a meter photo
# showing 1 of the right side's windows.
HOUSE = [
    photo("Property Front", "04.jpg", window=3, exterior_door=1),
    photo("Property Front", "05.jpg", window=4, exterior_door=1),
    photo("Property Left Side", window=2, garage_door=1),
    photo("Property Right Side", window=3),
    photo("Gas Meter", window=1),
]


# ------------------------------------------------------------------ one side


@pytest.mark.parametrize(
    ("counts", "most", "median"),
    [
        ([], 0, 0),
        ([5], 5, 5),
        ([5, 8], 8, 7),
        ([4, 4, 9], 9, 4),
        ([0, 0], 0, 0),
        ([1, 2, 3, 4], 4, 3),
    ],
)
def test_a_sides_count_is_the_largest_of_its_photos(
    counts: list[int], most: int, median: int
) -> None:
    assert os_.side_max(counts) == most
    assert os_.side_median(counts) == median
    # Never more than one photo shows, never less than any photo shows.
    assert all(os_.side_max(counts) >= n for n in counts)


# ------------------------------------------------------------------ the house


def test_each_side_takes_its_largest_photo_and_the_sides_are_added() -> None:
    found = os_.by_side(HOUSE, sorted(ci.OPENINGS))
    assert found.aside is None and not found.aside_keys
    window = found.counts["window"]
    assert [(s.side, s.count, len(s.photos)) for s in window.sides] == [
        ("front", 4, 2),
        ("left", 2, 1),
        ("right", 3, 1),
    ]
    assert window.count == 9  # every photo added would be 13
    assert window.missing == ("rear",)
    assert window.untied == (("Gas Meter", 1),)
    assert found.counts["exterior_door"].count == 1  # seen in both front photos: once
    assert found.counts["garage_door"].count == 1
    # The meter group shows no door: not named on the door's row.
    assert found.counts["exterior_door"].untied == ()


def test_every_count_names_its_photos_side_and_source_date() -> None:
    window = os_.by_side(HOUSE, ["window"]).counts["window"]
    record = window.record()
    assert record["rule"] == "side_max" and record["count"] == 9
    front = record["sides"][0]
    assert front["side"] == "front" and front["count"] == 4
    assert [p["file"] for p in front["photos"]] == ["04.jpg", "05.jpg"]
    assert [p["count"] for p in front["photos"]] == [3, 4]
    for p in front["photos"]:
        uuid.UUID(p["document"])
        # The files carry no date taken (152.6): said, with the upload day as the bound.
        assert p["taken"] is None and p["uploaded"] == "2026-10-29"
    assert record["missing"] == ["rear"]
    assert record["untied"] == [{"group": "Gas Meter", "count": 1}]
    words = window.words()
    assert "front 4 (the largest of 2 photos)" in words
    assert "no photo of the rear: not counted" in words
    assert '"Gas Meter" 1' in words


def test_the_reasons_map_to_the_catalogue() -> None:
    window = os_.by_side(HOUSE, ["window"]).counts["window"]
    reasons = window.reasons()
    assert reasons == [
        "measure:SIDE_NOT_PHOTOGRAPHED:rear",
        "site:COUNT_UNTIED_VIEWS:Gas Meter",
    ]
    assert [code_for_reason(r) for r in reasons] == ["BASIS-ASSETS-026", "BASIS-CHECK-078"]
    # Four sides photographed and nothing untied: no reason.
    whole = [*HOUSE[:4], photo("Property Rear", window=2)]
    assert os_.by_side(whole, ["window"]).counts["window"].reasons() == []


def test_the_order_of_the_photos_does_not_change_anything() -> None:
    first = os_.by_side(HOUSE, ["window", "exterior_door"])
    for seed in range(20):
        shuffled = list(HOUSE)
        random.Random(seed).shuffle(shuffled)
        again = os_.by_side(shuffled, ["exterior_door", "window"])
        assert {k: v.record() for k, v in again.counts.items()} == {
            k: v.record() for k, v in first.counts.items()
        }


def test_compass_names_are_their_own_four_sides() -> None:
    found = os_.by_side(
        [photo("North elevation", window=5), photo("East wall", window=2)], ["window"]
    )
    window = found.counts["window"]
    assert [s.side for s in window.sides] == ["north", "east"]
    assert window.missing == ("south", "west")


def test_back_is_the_rear_and_a_name_with_two_sides_is_tied_to_neither() -> None:
    found = os_.by_side(
        [
            photo("Back of house", window=4),
            photo("Front", window=6),
            photo("Front left corner", window=9),
        ],
        ["window"],
    )
    window = found.counts["window"]
    assert [(s.side, s.count) for s in window.sides] == [("front", 6), ("rear", 4)]
    assert window.untied == (("Front left corner", 9),)


# ------------------------------------------------------------------ standing aside


def test_no_group_named_for_a_side_stands_aside() -> None:
    found = os_.by_side([photo("IMG_1234", window=4), photo("Gas Meter", window=1)], ["window"])
    assert found.counts == {} and found.aside is not None
    assert found.stood_aside("window") == found.aside
    assert os_.by_side([], ["window"]).aside is not None


def test_mixed_relative_and_compass_names_stand_aside() -> None:
    found = os_.by_side([photo("Front", window=4), photo("North side", window=2)], ["window"])
    assert found.counts == {} and "both ways" in (found.aside or "")


def test_an_untied_group_showing_more_than_the_sides_stands_aside_for_that_label() -> None:
    """The planted mistake: the sides photographed are the front alone (2 windows) and the
    parking-lot photo shows 7; adding nothing for it would price 2 of the 9."""
    found = os_.by_side(
        [photo("Property Front", window=2, exterior_door=1), photo("Parking Lot", window=7)],
        ["window", "exterior_door"],
    )
    assert "window" not in found.counts
    assert "Parking Lot" in found.stood_aside("window")  # type: ignore[operator]
    # The door is unaffected: the parking lot shows none.
    assert found.counts["exterior_door"].count == 1
    assert found.stood_aside("exterior_door") is None


# ------------------------------------------------------------------ with counted items


def row(key: str, room: str | None, count: int | None = 1, **kw: Any) -> ci.Row:
    return ci.Row(id=uuid.uuid4(), key=key, side=ci.side_of(room), count=count, **kw)


def test_the_side_count_replaces_the_outside_groups_sum() -> None:
    by_side = os_.by_side(HOUSE, sorted(ci.OPENINGS))
    front = row("window", "exterior", 7)  # the room step's count of the two front photos
    left = row("window", "exterior", 2)
    meter = row("window", "exterior", 1)
    bed = row("window", "bedroom", 3)
    rows = [front, left, meter, bed]
    before = ci.plan(rows, "once")
    assert before.totals[front.id].count == 10  # 7 + 2 + 1 outside
    made = ci.plan(rows, "once", by_side)
    total = made.totals[front.id]
    assert (total.count, total.outside, total.counted_on, total.carried) == (9, 9, "outside", 9)
    assert not total.summed  # one count per side, not a sum of overlapping groups
    assert total.by_side is by_side.counts["window"]
    assert total.record()["by_side"]["count"] == 9
    # The other rows are folded onto the carrying row, as before.
    assert set(made.followers) == {left.id, meter.id, bed.id}
    assert "by side" in total.formula(
        {front.id: "Front", left.id: "Left", meter.id: "Gas Meter", bed.id: "Bed"}
    )


def test_outside_rows_alone_are_one_opening_by_side() -> None:
    """Today two outside groups of a window with no inside row are each priced; by side they
    are views of the sides counted, priced once."""
    by_side = os_.by_side(HOUSE, ["window"])
    front, meter = row("window", "exterior", 7), row("window", "exterior", 1)
    assert not ci.plan([front, meter], "once").totals
    made = ci.plan([front, meter], "once", by_side)
    assert made.totals[front.id].count == 9 and set(made.followers) == {meter.id}
    assert "every outside row" in made.totals[front.id].formula({front.id: "F", meter.id: "M"})


def test_inside_still_wins_when_it_counts_more() -> None:
    by_side = os_.by_side(HOUSE, ["window"])
    front, bed = row("window", "exterior", 7), row("window", "bedroom", 12)
    total = ci.plan([front, bed], "once", by_side).totals[bed.id]
    assert (total.count, total.counted_on, total.outside) == (12, "inside", 9)
    assert "the 9 from outside" in total.formula({front.id: "F", bed.id: "Bed"})


def test_an_engineer_decision_on_an_outside_row_stands_the_rule_aside() -> None:
    by_side = os_.by_side(HOUSE, ["window"])
    front = row("window", "exterior", 7, quantity=11, engineer=True)
    left, bed = row("window", "exterior", 2), row("window", "bedroom", 3)
    made = ci.plan([front, left, bed], "once", by_side)
    assert "engineer" in made.sides_aside["window"]
    total = next(iter(made.totals.values()))
    assert total.by_side is None and total.record()["by_side"]["stood_aside"]
    # Exactly what the rule does with the setting off.
    off = ci.plan([front, left, bed], "once")
    assert {k: v.count for k, v in off.totals.items()} == {
        k: v.count for k, v in made.totals.items()
    }
    assert off.counts == made.counts and off.followers == made.followers


def test_photos_showing_none_where_the_groups_count_some_stand_aside() -> None:
    """Two readings disagree (the per-photo rows and the room step): 0 never replaces a
    count."""
    blank = os_.by_side([photo("Property Front"), photo("Property Rear")], ["window"])
    assert blank.counts["window"].count == 0
    front, bed = row("window", "exterior", 6), row("window", "bedroom", 2)
    made = ci.plan([front, bed], "once", blank)
    assert made.totals[front.id].count == 6 and "show none" in made.sides_aside["window"]


def test_a_label_no_side_photo_shows_stands_aside() -> None:
    by_side = os_.by_side([photo("Property Front", window=3)], ["window", "garage_door"])
    garage, inside = row("garage_door", "exterior", 1), row("garage_door", "garage", 1)
    made = ci.plan([garage, inside], "once", by_side)
    # garage_door has a SideCount of 0 and the outside row counts 1: aside, counted as before.
    assert made.totals[garage.id].count == 1 and "garage_door" in made.sides_aside


def test_suggest_and_per_group_ignore_the_side_count() -> None:
    by_side = os_.by_side(HOUSE, ["window"])
    rows = [row("window", "exterior", 7), row("window", "bedroom", 3)]
    for mode in ("suggest", "per_group"):
        assert ci.plan(rows, mode, by_side) == ci.plan(rows, mode)  # type: ignore[arg-type]


def test_off_is_the_rule_before() -> None:
    """``by_side=None`` (the setting off) is today's plan, row for row, on random houses."""
    rng = random.Random(191)
    rooms = ["exterior", "parking", "bedroom", "garage", "hallway", "other", None]
    for _ in range(200):
        rows = [
            row(
                rng.choice(sorted(ci.OPENINGS)),
                rng.choice(rooms),
                rng.choice([None, 0, 1, 2, 5]),
                engineer=rng.random() < 0.1,
            )
            for _ in range(rng.randint(0, 8))
        ]
        assert ci.plan(rows, "once", None) == ci.plan(rows, "once")


# ------------------------------------------------------------------ tied by image match (192)

KEYS = sorted(ci.OPENINGS)
PARKING = photo("Parking Lot", "08.jpg", window=4)
LEFT_DOC = HOUSE[2].document


def tied(side: str, score: int = 18, second: int = 5) -> os_.PhotoTie:
    return os_.PhotoTie(
        outcome="tied",
        side=side,
        score=score,
        second=second,
        threshold=14,
        matched=LEFT_DOC,
        matched_file="Property Left Side.jpg",
        spread=0.06,
    )


def test_no_ties_is_byte_for_byte_the_rule_without_them() -> None:
    """``ties=None`` (the setting off) gives the same records as section 191's rule, with no
    ``ties`` key and no ``tied_by`` on any photo, whatever else is in the house."""
    photos = [*HOUSE, PARKING]
    before = os_.by_side(photos, KEYS)
    off = os_.by_side(photos, KEYS, None)
    assert {k: v.record() for k, v in off.counts.items()} == {
        k: v.record() for k, v in before.counts.items()
    }
    for count in off.counts.values():
        assert "ties" not in count.record()
        assert all("tied_by" not in p for s in count.record()["sides"] for p in s["photos"])
        assert os_.TIED_REASON not in " ".join(count.reasons())


def test_a_photo_tied_by_image_match_counts_toward_its_side() -> None:
    found = os_.by_side([*HOUSE, PARKING], KEYS, {PARKING.document: tied("left")})
    window = found.counts["window"]
    # The left side's largest photo is now the parking lot's (4 over its own 2).
    assert [(s.side, s.count) for s in window.sides] == [("front", 4), ("left", 4), ("right", 3)]
    assert window.count == 11
    left = window.record()["sides"][1]
    parking = next(p for p in left["photos"] if p["group"] == "Parking Lot")
    assert parking["tied_by"] == os_.TIED_BY == "image_match"
    assert (parking["score"], parking["matched"], parking["matched_file"]) == (
        18,
        str(LEFT_DOC),
        "Property Left Side.jpg",
    )
    # A photo tied by its group's name carries no tie fields.
    assert all("tied_by" not in p for p in left["photos"] if p["group"] != "Parking Lot")
    # No longer untied (the gas meter still is); the row says which group was tied.
    assert window.untied == (("Gas Meter", 1),)
    assert window.reasons() == [
        "measure:SIDE_NOT_PHOTOGRAPHED:rear",
        "site:COUNT_UNTIED_VIEWS:Gas Meter",
        "site:COUNT_VIEW_TIED:Parking Lot -> left",
    ]
    assert [code_for_reason(r) for r in window.reasons()] == [
        "BASIS-ASSETS-026",
        "BASIS-CHECK-078",
        "BASIS-CHECK-079",
    ]
    assert "left 4 (the largest of 2 photos, 1 tied by image match)" in window.words()
    (attempt,) = window.record()["ties"]
    assert attempt["group"] == "Parking Lot" and attempt["outcome"] == "tied"
    assert attempt["document"] == str(PARKING.document)


@pytest.mark.parametrize(
    "answer",
    [
        os_.PhotoTie("two_sides", None, 20, 16, 14, LEFT_DOC, "x.jpg", 0.1, ("left", "rear")),
        os_.PhotoTie("refused", None, 9, 4, 14, LEFT_DOC, "x.jpg", 0.05),
        os_.PhotoTie("refused", None, 0, 0, 14, note="the photo could not be read"),
    ],
)
def test_two_sides_or_a_refusal_leaves_the_photo_untied_and_kept(answer: os_.PhotoTie) -> None:
    found = os_.by_side([*HOUSE, PARKING], KEYS, {PARKING.document: answer})
    window = found.counts["window"]
    assert window.count == 9  # as without the match
    assert ("Parking Lot", 4) in window.untied
    assert not any(r.startswith(os_.TIED_REASON) for r in window.reasons())
    (attempt,) = window.record()["ties"]
    assert attempt["outcome"] == answer.outcome and attempt["side"] is None
    if answer.sides:
        assert attempt["sides"] == ["left", "rear"]
    if answer.note:
        assert attempt["note"] == answer.note


def test_only_the_photo_tied_joins_a_side_not_its_whole_group() -> None:
    other = photo("Parking Lot", "08b.jpg", window=6)
    found = os_.by_side(
        [*HOUSE, PARKING, other],
        KEYS,
        {
            PARKING.document: tied("left"),
            other.document: os_.PhotoTie("refused", None, 3, 2, 14),
        },
    )
    window = found.counts["window"]
    left = next(s for s in window.sides if s.side == "left")
    assert [p.file for p in left.photos] == ["08.jpg", "Property Left Side.jpg"]
    assert ("Parking Lot", 6) in window.untied


def test_a_tied_photo_showing_more_than_the_sides_counts_instead_of_standing_aside() -> None:
    """Untied, a parking-lot photo of 20 windows makes the rule stand aside for the label (it
    shows more than the sides together); tied to the left, it is the left side's count."""
    big = photo("Parking Lot", "08.jpg", window=20)
    assert os_.by_side([*HOUSE, big], KEYS).stood_aside("window") is not None
    found = os_.by_side([*HOUSE, big], KEYS, {big.document: tied("left")})
    assert found.stood_aside("window") is None
    assert found.counts["window"].count == 4 + 20 + 3


def test_a_tie_does_not_change_the_order_independence() -> None:
    photos = [*HOUSE, PARKING]
    ties = {PARKING.document: tied("left")}
    first = {k: v.record() for k, v in os_.by_side(photos, KEYS, ties).counts.items()}
    for seed in range(5):
        shuffled = list(photos)
        random.Random(seed).shuffle(shuffled)
        again = os_.by_side(shuffled, KEYS, ties).counts
        assert {k: v.record() for k, v in again.items()} == first


def test_the_references_are_the_photos_named_for_a_side() -> None:
    named, loose = os_.references([*HOUSE, PARKING])
    assert [(side, p.group) for side, p in named] == [
        ("front", "Property Front"),
        ("front", "Property Front"),
        ("left", "Property Left Side"),
        ("right", "Property Right Side"),
    ]
    assert [p.group for p in loose] == ["Gas Meter", "Parking Lot"]


def test_a_tied_photo_joins_only_the_labels_it_shows() -> None:
    """The parking lot shows windows and no door: the door's count, record and reasons are
    the rule's own, with no tie in them (192.7: on the client the door rows were flagged
    otherwise)."""
    ties = {PARKING.document: tied("left")}
    with_tie = os_.by_side([*HOUSE, PARKING], KEYS, ties)
    without = os_.by_side([*HOUSE, PARKING], KEYS, None)
    for key in ("exterior_door", "garage_door"):
        record = with_tie.counts[key].record()
        assert record.pop("ties") == []
        assert record == without.counts[key].record()
        assert with_tie.counts[key].reasons() == without.counts[key].reasons()
    assert len(with_tie.counts["window"].record()["ties"]) == 1
